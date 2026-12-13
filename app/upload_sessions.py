"""分片上传会话：分片与元数据暂存在桶内的 _uploads/ 前缀下，支持断点续传。

真实对象存储应改用 multipart upload（CreateMultipartUpload / UploadPart /
CompleteMultipartUpload）；本实现用「每片一个对象 + 一个 meta.json」达到同样语义。
分片登记表（sai_recording_part）负责 (upload_id, part_no) 唯一性，防重传。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from app.storage import ObjectNotFound, PrivateBucket

PREFIX = "_uploads"


class UploadSessionError(Exception):
    pass


@dataclass
class UploadSession:
    upload_id: str
    recording_id: str
    visit_id: str
    org_id: str
    site_id: str
    created_by: str
    total_chunks: int
    filename: str
    duration_sec: int | None = None
    received: set[int] = field(default_factory=set)

    def to_json(self) -> dict:
        return {
            "upload_id": self.upload_id,
            "recording_id": self.recording_id,
            "visit_id": self.visit_id,
            "org_id": self.org_id,
            "site_id": self.site_id,
            "created_by": self.created_by,
            "total_chunks": self.total_chunks,
            "filename": self.filename,
            "duration_sec": self.duration_sec,
            "received": sorted(self.received),
        }


class UploadSessionStore:
    def __init__(self, bucket: PrivateBucket) -> None:
        self.bucket = bucket

    def _meta_key(self, upload_id: str) -> str:
        return f"{PREFIX}/{upload_id}/meta.json"

    def part_key(self, upload_id: str, index: int) -> str:
        """分片对象的键（公开给分片登记表使用）。"""
        return f"{PREFIX}/{upload_id}/parts/{index:06d}.part"

    def _part_key(self, upload_id: str, index: int) -> str:
        return self.part_key(upload_id, index)

    def create(self, **kwargs) -> UploadSession:
        session = UploadSession(upload_id=uuid.uuid4().hex, **kwargs)
        self.save(session)
        return session

    def save(self, session: UploadSession) -> None:
        self.bucket.put(self._meta_key(session.upload_id), json.dumps(session.to_json()).encode("utf-8"))

    def load(self, upload_id: str) -> UploadSession | None:
        try:
            raw = self.bucket.get(self._meta_key(upload_id))
        except ObjectNotFound:
            return None
        data = json.loads(raw)
        data["received"] = set(data.get("received", []))
        return UploadSession(**data)

    def put_chunk(self, session: UploadSession, index: int, data: bytes) -> bool:
        """写入分片。已存在同样大小的分片时跳过（断点续传幂等），返回是否新写入。"""
        key = self._part_key(session.upload_id, index)
        existing = self.bucket.head(key)
        if existing is not None and existing.size_bytes == len(data):
            session.received.add(index)
            self.save(session)
            return False
        self.bucket.put(key, data)
        session.received.add(index)
        self.save(session)
        return True

    def total_bytes(self, session: UploadSession) -> int:
        total = 0
        for index in session.received:
            meta = self.bucket.head(self._part_key(session.upload_id, index))
            if meta is not None:
                total += meta.size_bytes
        return total

    def is_complete(self, session: UploadSession) -> bool:
        return len(session.received) == session.total_chunks

    def assemble(self, session: UploadSession, dest: Path) -> tuple[int, str, bytes]:
        """按序拼接分片到 dest，返回 (size, sha256, 文件头 64 字节)。"""
        digest = hashlib.sha256()
        size = 0
        head = b""
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as out:
            for index in range(session.total_chunks):
                part = self.bucket.get(self._part_key(session.upload_id, index))
                if len(head) < 64:
                    head += part[: 64 - len(head)]
                digest.update(part)
                size += len(part)
                out.write(part)
        return size, digest.hexdigest(), head

    def discard(self, upload_id: str) -> None:
        session = self.load(upload_id)
        if session is None:
            return
        for index in sorted(session.received):
            try:
                self.bucket.delete(self._part_key(upload_id, index))
            except ObjectNotFound:
                pass
        try:
            self.bucket.delete(self._meta_key(upload_id))
        except ObjectNotFound:
            pass
