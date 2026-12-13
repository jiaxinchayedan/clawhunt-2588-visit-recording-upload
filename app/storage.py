"""私有对象存储桶接口。

本环境没有 boto3、也没有对象存储服务，因此这里给出：
1. `PrivateBucket` 协议 —— 生产实现（客户自有云账号下的私有桶）需要满足的接口；
2. `LocalPrivateBucket` —— 本地文件系统实现的服务端加密**接口桩**，仅用于开发与测试；
3. `ClientError` —— 与 botocore.exceptions.ClientError 同形的桩异常，用于注入删除失败。

替换位置：`app/main.py` 与 `app/tasks/cleanup.py` 中构造 bucket 的地方，
把 `LocalPrivateBucket` 换成真实实现（见 README「对接点」）。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

from app.clock import now_utc


class StorageError(Exception):
    """对象存储操作失败。"""


class ObjectNotFound(StorageError):
    """对象不存在。"""


class BucketPublicReadForbidden(StorageError):
    """桶被配置成公开读，拒绝启动。"""


class ClientError(StorageError):
    """与 botocore.exceptions.ClientError 同形的桩异常。

    真实环境由 boto3 抛出；本环境没有 boto3，检查脚本与测试用它注入删除失败。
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


class PrivateBucket(Protocol):
    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> ObjectMeta: ...
    def put_file(self, key: str, path: Path, content_type: str = "application/octet-stream") -> ObjectMeta: ...
    def get(self, key: str) -> bytes: ...
    def head(self, key: str) -> ObjectMeta | None: ...
    def delete(self, key: str) -> None: ...


class LocalPrivateBucket:
    """本地文件系统版私有桶接口桩。

    - 目录结构：<root>/<bucket>/<object_key>，对象键由调用方给出。
    - 每个对象附带 <key>.meta.json，记录服务端加密标记（sse）、大小、sha256。
    - **注意**：本地文件系统没有真正的服务端加密能力，这里只写加密标记，
      不做任何加密。真实加密由对象存储的服务端加密（SSE）提供。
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
        if not key or key.startswith("/") or ".." in Path(key).parts:
            raise StorageError(f"非法对象键: {key!r}")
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


def open_stream(bucket: PrivateBucket, key: str) -> BinaryIO:  # pragma: no cover - 桩未实现流式读
    raise NotImplementedError("接口桩不支持流式读取，真实实现应返回对象存储的流")
