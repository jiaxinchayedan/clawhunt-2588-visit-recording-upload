"""检查脚本公用脚手架。

每个检查脚本都可独立运行：python checks/0X_check_xxx.py
脚本只使用虚构数据；数据库用 SQLite 文件，对象存储用本地目录桩。
"""
from __future__ import annotations

import json
import os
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
    return f"sqlite:///{(workspace / 'sai.db').as_posix()}"


def build(workspace: Path) -> SimpleNamespace:
    """构造应用：SQLite 文件库 + 本地私有桶桩 + IAM 四角色桩。"""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine

    from app.config import Settings
    from app.db import Base, make_session_factory
    from app.iam import StaticIAMStub, UserContext
    from app.main import create_app
    from app.storage import LocalPrivateBucket

    engine = create_engine(db_url(workspace))
    Base.metadata.create_all(engine)
    session_factory = make_session_factory(engine)

    settings = Settings(
        database_url=db_url(workspace),
        storage_endpoint="",
        storage_access_key="",
        storage_secret_key="",
        storage_bucket=BUCKET,
        storage_region="cn-north-1",
        storage_sse="AES256",
        storage_local_root=str(workspace / "storage"),
        storage_public_read=False,
        retention_days=30,
        presign_secret="check-presign-secret",
        presign_ttl_seconds=600,
        cleanup_log_path=str(workspace / "logs" / "cleanup.jsonl"),
    )
    bucket = LocalPrivateBucket(
        root=settings.storage_local_root,
        bucket=settings.storage_bucket,
        sse=settings.storage_sse,
        public_read=False,
    )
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
    from sqlalchemy import create_engine

    from app.db import Base, make_session_factory
    from app.models import RecordingStatus, SaiRecording
    from app.storage import LocalPrivateBucket

    engine = create_engine(db_url(workspace))
    Base.metadata.create_all(engine)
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
        bucket = LocalPrivateBucket(root=workspace / "storage", bucket=BUCKET, sse="AES256", public_read=False)
        bucket.put(object_key, wav_bytes())
    engine.dispose()
    return rec_id


RUNNER_TEMPLATE = '''import sys
sys.path.insert(0, r"__REPO__")
from app.tasks import cleanup as c
from app.storage import ClientError, LocalPrivateBucket

FAIL_ON_CALL = __FAIL_ON__

class Bucket(LocalPrivateBucket):
    calls = 0

    def delete(self, key):
        Bucket.calls += 1
        if FAIL_ON_CALL is not None and Bucket.calls == FAIL_ON_CALL:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "injected delete failure"}}, "DeleteObject")
        return super().delete(key)

c.LocalPrivateBucket = Bucket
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
            "SAI_STORAGE_LOCAL_ROOT": str(workspace / "storage"),
            "SAI_STORAGE_BUCKET": BUCKET,
            "SAI_CLEANUP_LOG_PATH": str(workspace / "logs" / "cleanup.jsonl"),
            "SAI_PRESIGN_SECRET": "check-presign-secret",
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
