"""检查脚本公用脚手架。

每个检查脚本都可独立运行：python checks/0X_check_xxx.py
脚本只使用虚构数据。

数据库与对象存储默认用 SQLite 文件与本地目录桩。设置
SAI_TEST_DATABASE_URL（PostgreSQL）与 SAI_TEST_STORAGE_ENDPOINT / _ACCESS_KEY / _SECRET_KEY
之后，检查脚本改在 PostgreSQL（先 alembic upgrade head）与真实 S3 兼容服务上运行。
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

EVIDENCE = REPO / "evidence"

ORG = "org-demo"
SITE = "site-demo"
VISIT = "visit-demo"
UPLOADER = "user-uploader"
SUPERVISOR = "user-supervisor"
AUDITOR = "user-auditor"
STRANGER = "user-stranger"

BUCKET = "check-bucket"

TEST_DATABASE_URL = os.environ.get("SAI_TEST_DATABASE_URL", "").strip()
USE_PG = TEST_DATABASE_URL.startswith("postgres")
STORAGE_ENDPOINT = os.environ.get("SAI_TEST_STORAGE_ENDPOINT", "").strip()
USE_S3 = bool(STORAGE_ENDPOINT)
STORAGE_REGION = os.environ.get("SAI_TEST_STORAGE_REGION", "us-east-1")
STORAGE_SSE = os.environ.get("SAI_TEST_STORAGE_SSE", "AES256")

_PREPARED = False
_STORAGE_READY = False


def wav_bytes(payload: bytes = b"\x00" * 64) -> bytes:
    return b"RIFF" + (36 + len(payload)).to_bytes(4, "little") + b"WAVEfmt " + payload


def mp3_bytes() -> bytes:
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 32


def aac_bytes() -> bytes:
    return b"\xFF\xF1\x50\x80\x02\x00\x00" + b"\x00" * 32


def m4a_bytes() -> bytes:
    return b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 32


TXT_CONTENT = b"Hello, this is a plain text file pretending to be audio.\n" * 4


def new_workspace(name: str) -> Path:
    path = Path(tempfile.mkdtemp(prefix=f"sai-check-{name}-"))
    (path / "storage").mkdir(parents=True, exist_ok=True)
    (path / "logs").mkdir(parents=True, exist_ok=True)
    return path


def db_url(workspace: Path) -> str:
    return TEST_DATABASE_URL if USE_PG else f"sqlite:///{(workspace / 'sai.db').as_posix()}"


def engine_for(workspace: Path):
    from sqlalchemy import create_engine

    return create_engine(db_url(workspace))


def prepare_database(workspace: Path) -> None:
    """PostgreSQL：alembic upgrade head 后清空三张业务表；SQLite：create_all。

    每个检查进程只执行一次，保证检查之间互不干扰。
    """
    global _PREPARED
    if _PREPARED:
        return
    from sqlalchemy import create_engine

    from app.db import Base

    if USE_PG:
        env = dict(os.environ, SAI_DATABASE_URL=TEST_DATABASE_URL)
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(REPO),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"alembic upgrade head 失败（exit={proc.returncode}）：\n{proc.stdout}\n{proc.stderr}")
        engine = create_engine(TEST_DATABASE_URL)
        with engine.begin() as conn:
            conn.exec_driver_sql("TRUNCATE TABLE cleanup_log, sai_recording_part, sai_recording")
    else:
        engine = create_engine(db_url(workspace))
        Base.metadata.create_all(engine)
    engine.dispose()
    _PREPARED = True


def s3_client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=STORAGE_ENDPOINT,
        aws_access_key_id=os.environ["SAI_TEST_STORAGE_ACCESS_KEY"],
        aws_secret_access_key=os.environ["SAI_TEST_STORAGE_SECRET_KEY"],
        region_name=STORAGE_REGION,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def prepare_storage() -> None:
    """S3 模式：检查用的桶不存在就创建（每个检查进程只做一次）。"""
    global _STORAGE_READY
    if _STORAGE_READY or not USE_S3:
        return
    from botocore.exceptions import ClientError

    client = s3_client()
    try:
        client.head_bucket(Bucket=BUCKET)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchBucket"}:
            client.create_bucket(Bucket=BUCKET)
        else:
            raise
    _STORAGE_READY = True


def make_settings(workspace: Path):
    from app.config import Settings

    return Settings(
        database_url=db_url(workspace),
        storage_endpoint=STORAGE_ENDPOINT,
        storage_access_key=os.environ.get("SAI_TEST_STORAGE_ACCESS_KEY", "") if USE_S3 else "",
        storage_secret_key=os.environ.get("SAI_TEST_STORAGE_SECRET_KEY", "") if USE_S3 else "",
        storage_bucket=BUCKET,
        storage_region=STORAGE_REGION,
        storage_sse=STORAGE_SSE,
        storage_local_root=str(workspace / "storage"),
        storage_public_read=False,
        retention_days=30,
        presign_secret=secrets.token_urlsafe(32),  # 检查内随机生成，不写死密钥
        presign_ttl_seconds=600,
        cleanup_log_path=str(workspace / "logs" / "cleanup.jsonl"),
    )


def build(workspace: Path) -> SimpleNamespace:
    """构造应用：数据库 + 桶（真实 S3 或本地桩）+ IAM 四角色桩。"""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine

    from app.db import make_session_factory
    from app.iam import StaticIAMStub, UserContext
    from app.main import create_app
    from app.storage import build_bucket

    prepare_database(workspace)
    prepare_storage()
    engine = create_engine(db_url(workspace))
    session_factory = make_session_factory(engine)

    settings = make_settings(workspace)
    bucket = build_bucket(settings)
    iam = StaticIAMStub(
        {
            UPLOADER: UserContext(UPLOADER, ORG, SITE, frozenset({"sales"})),
            SUPERVISOR: UserContext(SUPERVISOR, ORG, SITE, frozenset({"sales_manager"})),
            AUDITOR: UserContext(AUDITOR, ORG, SITE, frozenset({"auditor"})),
            STRANGER: UserContext(STRANGER, ORG, SITE, frozenset({"sales"})),
        },
        supervisors={UPLOADER: {SUPERVISOR}},
    )
    app = create_app(
        settings=settings,
        bucket=bucket,
        iam_factory=lambda headers: iam,
        session_factory=session_factory,
    )
    return SimpleNamespace(
        client=TestClient(app),
        session_factory=session_factory,
        bucket=bucket,
        settings=settings,
        iam=iam,
        engine=engine,
        app=app,
    )


def auth(user_id: str) -> dict[str, str]:
    return {"X-User-Id": user_id}


def fetch_presigned(client, url: str):
    """取回预签名链接：相对路径走 TestClient；存储服务签发的绝对 URL 直连存储服务。"""
    if url.startswith("http://") or url.startswith("https://"):
        import httpx

        return httpx.get(url, timeout=30)
    return client.get(url)


def post_chunk(client, *, data: bytes, filename: str, chunk_index: int, total_chunks: int,
               duration_sec: int = 120, upload_id: str | None = None, user_id: str = UPLOADER,
               visit_id: str = VISIT):
    form = {
        "chunk_index": str(chunk_index),
        "total_chunks": str(total_chunks),
        "duration_sec": str(duration_sec),
    }
    if upload_id:
        form["upload_id"] = upload_id
    return client.post(
        f"/api/sai/visits/{visit_id}/recordings",
        files={"chunk": (filename, data, "application/octet-stream")},
        data=form,
        headers=auth(user_id),
    )


def seed_recording(workspace: Path, *, object_key: str, retention_until: datetime,
                   status: str = "transcribed", with_object: bool = True) -> str:
    """直接写库造一条录音（用于清理任务检查）。"""
    from app.db import make_session_factory
    from app.models import RecordingStatus, SaiRecording
    from app.storage import build_bucket

    prepare_database(workspace)
    prepare_storage()
    engine = engine_for(workspace)
    session_factory = make_session_factory(engine)
    now = datetime.now(timezone.utc)
    rec_id = str(uuid.uuid4())
    with session_factory() as session:
        session.add(
            SaiRecording(
                id=uuid.UUID(rec_id),
                org_id=ORG,
                site_id=SITE,
                visit_id=VISIT,
                object_key=object_key,
                duration_sec=120,
                size_bytes=len(wav_bytes()),
                format="wav",
                sha256="0" * 64,
                status=RecordingStatus(status),
                retention_until=retention_until,
                uploader_id=UPLOADER,
                supervisor_id=SUPERVISOR,
                created_at=now,
                created_by=UPLOADER,
                updated_at=now,
            )
        )
        session.commit()
    if with_object:
        build_bucket(make_settings(workspace)).put(object_key, wav_bytes())
    engine.dispose()
    return rec_id


RUNNER_TEMPLATE = '''import sys
sys.path.insert(0, r"__REPO__")
from app.tasks import cleanup as c
from app.storage import ClientError, build_bucket

FAIL_ON_CALL = __FAIL_ON__
INNER = build_bucket(c.load_settings())


class Bucket:
    calls = 0

    def __getattr__(self, name):
        return getattr(INNER, name)

    def delete(self, key):
        Bucket.calls += 1
        if FAIL_ON_CALL is not None and Bucket.calls == FAIL_ON_CALL:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "injected delete failure"}}, "DeleteObject")
        return INNER.delete(key)


c.build_bucket = lambda settings: Bucket()
sys.exit(c.main([]))
'''


def run_cleanup_process(workspace: Path, *, fail_on_call: int | None = None):
    """在独立子进程里跑清理任务，返回 CompletedProcess（真实退出码 + 日志）。"""
    runner = workspace / "_run_cleanup.py"
    runner.write_text(
        RUNNER_TEMPLATE.replace("__REPO__", str(REPO)).replace("__FAIL_ON__", repr(fail_on_call)),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.update(
        {
            "SAI_DATABASE_URL": db_url(workspace),
            "SAI_STORAGE_ENDPOINT": STORAGE_ENDPOINT,
            "SAI_STORAGE_ACCESS_KEY": os.environ.get("SAI_TEST_STORAGE_ACCESS_KEY", "") if USE_S3 else "",
            "SAI_STORAGE_SECRET_KEY": os.environ.get("SAI_TEST_STORAGE_SECRET_KEY", "") if USE_S3 else "",
            "SAI_STORAGE_LOCAL_ROOT": str(workspace / "storage"),
            "SAI_STORAGE_BUCKET": BUCKET,
            "SAI_STORAGE_REGION": STORAGE_REGION,
            "SAI_STORAGE_SSE": STORAGE_SSE,
            "SAI_CLEANUP_LOG_PATH": str(workspace / "logs" / "cleanup.jsonl"),
            "SAI_PRESIGN_SECRET": secrets.token_urlsafe(32),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return subprocess.run(
        [sys.executable, str(runner)],
        env=env,
        cwd=str(REPO),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class Check:
    """极简检查记录器：打印每条结论，并把输出落盘到 evidence/。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.lines: list[str] = []
        self.ok = True
        self.note(f"== {name} ==")

    def note(self, message: str) -> None:
        print(message)
        self.lines.append(message)

    def check(self, condition: bool, message: str) -> None:
        self.note(("PASS  " if condition else "FAIL  ") + message)
        if not condition:
            self.ok = False

    def finish(self) -> int:
        self.note(f"RESULT {self.name}: {'PASS' if self.ok else 'FAIL'}")
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / f"{self.name}.txt").write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        return 0 if self.ok else 1


def dump_json(name: str, payload) -> None:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def days(offset: int) -> datetime:
    return utcnow() + timedelta(days=offset)
