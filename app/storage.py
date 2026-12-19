"""私有对象存储桶。

生产实现 `S3PrivateBucket`：用环境变量 SAI_STORAGE_ENDPOINT / SAI_STORAGE_ACCESS_KEY /
SAI_STORAGE_SECRET_KEY 连接客户自有云账号下的私有桶（AWS S3、阿里云 OSS、MinIO 等 S3
兼容服务）。上传时开启服务端加密；下载链接由存储服务签发（预签名 URL，10 分钟有效）；
启动时核对桶策略与 ACL，发现公开读即拒绝启动。

测试桩 `LocalPrivateBucket`：本地文件系统实现，只写 SSE 标记、不做真实加密，也不签发
存储预签名链接；仅用于单元测试与本地开发，禁止用于生产。

`ClientError`：与 botocore.exceptions.ClientError 同形。S3 客户端把 botocore 的错误翻译
成它，测试也用它注入删除失败。
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Protocol

from app.clock import now_utc

logger = logging.getLogger("sai.storage")

if TYPE_CHECKING:  # 避免与 config 形成导入环
    from app.config import Settings

try:  # boto3 只在接入真实对象存储时需要；本地桩与纯桩测试不依赖它
    from botocore.config import Config as _BotoConfig
    from botocore.exceptions import ClientError as _BotoClientError
except ImportError:  # pragma: no cover - 未安装 boto3 的环境
    _BotoConfig = None

    class _BotoClientError(Exception):  # type: ignore[no-redef]
        """boto3 未安装时的占位类型，使 except 子句保持合法。"""

SSE_ALGORITHMS = ("AES256", "aws:kms")
NOT_FOUND_CODES = frozenset({"NoSuchKey", "NoSuchBucket", "NotFound", "404"})
NO_POLICY_CODES = frozenset({"NoSuchBucketPolicy", "NoSuchPolicy"})
UNVERIFIABLE_CODES = frozenset(
    {"AccessDenied", "NotImplemented", "UnsupportedOperation", "MethodNotAllowed", "InvalidRequest"}
)
PUBLIC_READ_ACTIONS = frozenset({"s3:getobject", "s3:getobjectversion", "s3:*", "*"})
PUBLIC_ACL_GRANTEES = frozenset(
    {
        "http://acs.amazonaws.com/groups/global/AllUsers",
        "http://acs.amazonaws.com/groups/global/AuthenticatedUsers",
    }
)
PUBLIC_ACL_PERMISSIONS = frozenset({"READ", "READ_ACP", "FULL_CONTROL"})


class StorageError(Exception):
    """对象存储操作失败。"""


class ObjectNotFound(StorageError):
    """对象不存在。"""


class BucketPublicReadForbidden(StorageError):
    """桶被配置成公开读，拒绝启动。"""


class PresignUnsupported(StorageError):
    """当前桶实现不签发存储预签名链接（本地桩）。"""


class ClientError(StorageError):
    """与 botocore.exceptions.ClientError 同形的异常。

    S3 客户端把 botocore 的错误翻译成它；测试与检查脚本也用它注入删除失败。
    """

    def __init__(self, error_response: dict, operation_name: str = "DeleteObject") -> None:
        self.response = error_response
        self.operation_name = operation_name
        err = (error_response or {}).get("Error", {})
        super().__init__(
            f"An error occurred ({err.get('Code', 'Unknown')}) when calling "
            f"{operation_name}: {err.get('Message', '')}"
        )


@dataclass(frozen=True)
class ObjectMeta:
    key: str
    size_bytes: int
    sha256: str
    sse: str
    content_type: str


@dataclass(frozen=True)
class PresignedDownload:
    """存储服务签发的预签名下载链接。"""

    url: str
    expires_at: datetime
    issued_by: str = "storage"


class PrivateBucket(Protocol):
    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> ObjectMeta: ...
    def put_file(self, key: str, path: Path, content_type: str = "application/octet-stream") -> ObjectMeta: ...
    def get(self, key: str) -> bytes: ...
    def head(self, key: str) -> ObjectMeta | None: ...
    def delete(self, key: str) -> None: ...
    def presign_get(self, key: str, *, ttl_seconds: int) -> PresignedDownload: ...


def _check_key(key: str) -> str:
    if not key or key.startswith("/") or ".." in Path(key).parts:
        raise StorageError(f"非法对象键: {key!r}")
    return key


def _error_code(exc: Exception) -> str:
    return ((getattr(exc, "response", {}) or {}).get("Error", {}) or {}).get("Code", "")


def _http_status(exc: Exception) -> int | None:
    return ((getattr(exc, "response", {}) or {}).get("ResponseMetadata", {}) or {}).get("HTTPStatusCode")


def _is_not_found(exc: Exception) -> bool:
    return _error_code(exc) in NOT_FOUND_CODES or _http_status(exc) == 404


def _to_storage_error(exc: Exception, key: str) -> StorageError:
    """把 botocore 的错误翻译成本模块的异常类型。"""
    if _is_not_found(exc):
        return ObjectNotFound(f"{key}（{_error_code(exc) or _http_status(exc)}）")
    return ClientError(getattr(exc, "response", {}) or {}, getattr(exc, "operation_name", ""))


def _policy_allows_public_read(policy: dict) -> bool:
    """桶策略里是否存在无条件授予任何人读取对象的 Allow 语句。"""
    statements = policy.get("Statement", [])
    if isinstance(statements, dict):
        statements = [statements]
    for stmt in statements:
        if str(stmt.get("Effect", "")).lower() != "allow":
            continue
        principal = stmt.get("Principal", {})
        if isinstance(principal, str):
            is_public = principal == "*"
        else:
            aws = principal.get("AWS", principal.get("aws"))
            values = [aws] if isinstance(aws, str) else list(aws or [])
            is_public = "*" in values
        if not is_public:
            continue
        actions = stmt.get("Action", [])
        if isinstance(actions, str):
            actions = [actions]
        if not any(str(action).lower() in PUBLIC_READ_ACTIONS for action in actions):
            continue
        if stmt.get("Condition"):
            logger.warning(
                "桶策略含带条件的公开读语句，无法判定为公开读，请人工确认: %s",
                json.dumps(stmt, ensure_ascii=False)[:200],
            )
            continue
        return True
    return False


def _acl_grants_public_read(acl: dict) -> bool:
    for grant in acl.get("Grants", []):
        grantee = grant.get("Grantee", {})
        if grantee.get("URI") in PUBLIC_ACL_GRANTEES and grant.get("Permission") in PUBLIC_ACL_PERMISSIONS:
            return True
    return False


def _make_s3_client(*, endpoint: str, access_key: str, secret_key: str, region: str):
    try:
        import boto3
    except ImportError as exc:  # pragma: no cover - 依赖缺失
        raise StorageError("未安装 boto3，无法连接对象存储；请先 pip install -r requirements.txt") from exc
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=region,
        config=_BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=60,
            retries={"max_attempts": 3},
        ),
    )


class S3PrivateBucket:
    """S3 兼容私有桶客户端：服务端加密 + 存储服务签发的预签名下载链接。

    端点与密钥只来自环境变量（见 `build_bucket`），不在代码里保留任何默认值。
    """

    def __init__(
        self,
        *,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        region: str = "us-east-1",
        sse: str = "AES256",
        kms_key_id: str = "",
        public_read: bool = False,
        client=None,
        verify_private: bool = True,
    ) -> None:
        if public_read:
            raise BucketPublicReadForbidden("桶禁止公开读：SAI_STORAGE_PUBLIC_READ 必须为 false")
        if sse not in SSE_ALGORITHMS:
            raise StorageError(f"不支持的服务端加密算法 {sse!r}，可选 {' / '.join(SSE_ALGORITHMS)}")
        if not (endpoint and access_key and secret_key):
            raise StorageError(
                "对象存储端点与密钥必须来自环境变量 "
                "SAI_STORAGE_ENDPOINT / SAI_STORAGE_ACCESS_KEY / SAI_STORAGE_SECRET_KEY"
            )
        self.endpoint = endpoint
        self.bucket = bucket
        self.region = region
        self.sse = sse
        self.kms_key_id = kms_key_id
        self.client = client or _make_s3_client(
            endpoint=endpoint, access_key=access_key, secret_key=secret_key, region=region
        )
        if verify_private:
            self._verify_private_bucket()

    # ---- 内部 ----
    def _sse_args(self) -> dict:
        args = {"ServerSideEncryption": self.sse}
        if self.sse == "aws:kms" and self.kms_key_id:
            args["SSEKMSKeyId"] = self.kms_key_id
        return args

    def _verify_private_bucket(self) -> None:
        """启动时核对：桶可访问，且策略与 ACL 都没有把对象开放给任何人读。"""
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except _BotoClientError as exc:
            raise _to_storage_error(exc, f"bucket:{self.bucket}") from exc
        policy = self._read_bucket_policy()
        if policy is not None and _policy_allows_public_read(policy):
            raise BucketPublicReadForbidden(f"桶 {self.bucket} 的策略允许任何人读取对象，拒绝启动")
        if self._acl_allows_public_read():
            raise BucketPublicReadForbidden(f"桶 {self.bucket} 的 ACL 授予了公开读，拒绝启动")
        logger.info("对象存储桶 %s 可用，已确认非公开读，服务端加密=%s", self.bucket, self.sse)

    def _read_bucket_policy(self) -> dict | None:
        try:
            raw = self.client.get_bucket_policy(Bucket=self.bucket)["Policy"]
        except _BotoClientError as exc:
            code = _error_code(exc)
            if code in NO_POLICY_CODES:
                return None
            if code in UNVERIFIABLE_CODES:
                logger.warning("无法读取桶 %s 的策略（%s），请人工确认桶为私有", self.bucket, code)
                return None
            raise _to_storage_error(exc, f"bucket:{self.bucket}") from exc
        return json.loads(raw) if isinstance(raw, str) else raw

    def _acl_allows_public_read(self) -> bool:
        try:
            acl = self.client.get_bucket_acl(Bucket=self.bucket)
        except _BotoClientError as exc:
            code = _error_code(exc)
            if code in UNVERIFIABLE_CODES:
                logger.warning("无法读取桶 %s 的 ACL（%s），请人工确认桶为私有", self.bucket, code)
                return False
            raise _to_storage_error(exc, f"bucket:{self.bucket}") from exc
        return _acl_grants_public_read(acl)

    # ---- 接口 ----
    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> ObjectMeta:
        _check_key(key)
        digest = hashlib.sha256(data).hexdigest()
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
                Metadata={"sha256": digest},
                **self._sse_args(),
            )
        except _BotoClientError as exc:
            raise _to_storage_error(exc, key) from exc
        return ObjectMeta(key=key, size_bytes=len(data), sha256=digest, sse=self.sse, content_type=content_type)

    def put_file(self, key: str, path: Path, content_type: str = "application/octet-stream") -> ObjectMeta:
        _check_key(key)
        digest = hashlib.sha256()
        size = 0
        with open(path, "rb") as src:
            for block in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(block)
                size += len(block)
        try:
            # 大文件由 boto3 的托管传输自动走 multipart upload
            self.client.upload_file(
                str(path),
                self.bucket,
                key,
                ExtraArgs={"ContentType": content_type, "Metadata": {"sha256": digest.hexdigest()}, **self._sse_args()},
            )
        except _BotoClientError as exc:
            raise _to_storage_error(exc, key) from exc
        return ObjectMeta(key=key, size_bytes=size, sha256=digest.hexdigest(), sse=self.sse, content_type=content_type)

    def head(self, key: str) -> ObjectMeta | None:
        _check_key(key)
        try:
            resp = self.client.head_object(Bucket=self.bucket, Key=key)
        except _BotoClientError as exc:
            if _is_not_found(exc):
                return None
            raise _to_storage_error(exc, key) from exc
        return ObjectMeta(
            key=key,
            size_bytes=resp["ContentLength"],
            sha256=(resp.get("Metadata") or {}).get("sha256", ""),
            # 存储服务回报的实际加密方式，不是本地请求值
            sse=resp.get("ServerSideEncryption", ""),
            content_type=resp.get("ContentType", "application/octet-stream"),
        )

    def get(self, key: str) -> bytes:
        _check_key(key)
        try:
            resp = self.client.get_object(Bucket=self.bucket, Key=key)
        except _BotoClientError as exc:
            raise _to_storage_error(exc, key) from exc
        body = resp["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def delete(self, key: str) -> None:
        _check_key(key)
        # S3 删除不存在的键也返回成功；先 head 一次，保留「对象已不存在」的语义
        if self.head(key) is None:
            raise ObjectNotFound(key)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except _BotoClientError as exc:
            raise _to_storage_error(exc, key) from exc

    def presign_get(self, key: str, *, ttl_seconds: int) -> PresignedDownload:
        """由存储服务签发下载链接：签名与有效期由存储服务校验。"""
        _check_key(key)
        if ttl_seconds <= 0:
            raise StorageError(f"预签名有效期必须为正数，当前值={ttl_seconds}")
        try:
            url = self.client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=int(ttl_seconds),
            )
        except _BotoClientError as exc:
            raise _to_storage_error(exc, key) from exc
        return PresignedDownload(url=url, expires_at=now_utc() + timedelta(seconds=int(ttl_seconds)))


class LocalPrivateBucket:
    """本地文件系统版私有桶接口桩（仅测试与本地开发）。

    - 目录结构：<root>/<bucket>/<object_key>，对象键由调用方给出。
    - 每个对象附带 <key>.meta.json，记录服务端加密标记（sse）、大小、sha256。
    - **注意**：本地文件系统没有真正的服务端加密能力，这里只写加密标记，
      不做任何加密，也不签发存储预签名链接。真实加密与预签名由 S3PrivateBucket 提供。
    - 桶禁止公开读：构造时 public_read=True 直接拒绝。
    """

    def __init__(self, root: str | Path, bucket: str, sse: str = "AES256", public_read: bool = False) -> None:
        if public_read:
            raise BucketPublicReadForbidden("桶禁止公开读：SAI_STORAGE_PUBLIC_READ 必须为 false")
        self.root = Path(root)
        self.bucket = bucket
        self.sse = sse
        self.base = (self.root / bucket).resolve()
        self.base.mkdir(parents=True, exist_ok=True)

    # ---- 内部 ----
    def _path(self, key: str) -> Path:
        _check_key(key)
        path = (self.base / key).resolve()
        if self.base not in path.parents:
            raise StorageError(f"对象键越界: {key!r}")
        return path

    def _meta_path(self, key: str) -> Path:
        return self._path(key).with_name(self._path(key).name + ".meta.json")

    # ---- 接口 ----
    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> ObjectMeta:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        return self._write_meta(key, len(data), hashlib.sha256(data).hexdigest(), content_type)

    def put_file(self, key: str, path: Path, content_type: str = "application/octet-stream") -> ObjectMeta:
        dst = self._path(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        with open(path, "rb") as src, open(dst.with_name(dst.name + ".tmp"), "wb") as out:
            for block in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(block)
                size += len(block)
                out.write(block)
        dst.with_name(dst.name + ".tmp").replace(dst)
        return self._write_meta(key, size, digest.hexdigest(), content_type)

    def _write_meta(self, key: str, size: int, sha256: str, content_type: str) -> ObjectMeta:
        meta = ObjectMeta(key=key, size_bytes=size, sha256=sha256, sse=self.sse, content_type=content_type)
        self._meta_path(key).write_text(
            json.dumps(
                {
                    "key": key,
                    "size_bytes": size,
                    "sha256": sha256,
                    "sse": self.sse,
                    "content_type": content_type,
                    "created_at": now_utc().isoformat(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return meta

    def head(self, key: str) -> ObjectMeta | None:
        path = self._path(key)
        if not path.exists():
            return None
        raw = json.loads(self._meta_path(key).read_text(encoding="utf-8"))
        return ObjectMeta(
            key=raw["key"],
            size_bytes=raw["size_bytes"],
            sha256=raw["sha256"],
            sse=raw["sse"],
            content_type=raw["content_type"],
        )

    def get(self, key: str) -> bytes:
        path = self._path(key)
        if not path.exists():
            raise ObjectNotFound(key)
        return path.read_bytes()

    def delete(self, key: str) -> None:
        path = self._path(key)
        meta = self._meta_path(key)
        if not path.exists() and not meta.exists():
            raise ObjectNotFound(key)
        for target in (path, meta):
            if target.exists():
                target.unlink()

    def presign_get(self, key: str, *, ttl_seconds: int) -> PresignedDownload:
        raise PresignUnsupported("本地桩不签发存储预签名链接；测试与本地开发走接口内的 HMAC 令牌")


def build_bucket(settings: "Settings") -> PrivateBucket:
    """按配置构造桶：配了端点与密钥就用 S3 兼容客户端，否则退回本地桩。"""
    if settings.storage_endpoint:
        return S3PrivateBucket(
            endpoint=settings.storage_endpoint,
            access_key=settings.storage_access_key,
            secret_key=settings.storage_secret_key,
            bucket=settings.storage_bucket,
            region=settings.storage_region,
            sse=settings.storage_sse,
            kms_key_id=settings.storage_sse_kms_key_id,
            public_read=settings.storage_public_read,
        )
    logger.warning(
        "未配置 SAI_STORAGE_ENDPOINT：使用本地文件系统桩 LocalPrivateBucket"
        "（不做真实加密、不签发存储预签名链接），仅可用于测试与本地开发"
    )
    return LocalPrivateBucket(
        root=settings.storage_local_root,
        bucket=settings.storage_bucket,
        sse=settings.storage_sse,
        public_read=settings.storage_public_read,
    )


def open_stream(bucket: PrivateBucket, key: str) -> BinaryIO:  # pragma: no cover - 本单未使用流式读
    raise NotImplementedError("本单不提供流式读取；下载统一走预签名链接")
