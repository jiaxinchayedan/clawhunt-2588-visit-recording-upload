"""sai_recording / sai_recording_part / cleanup_log 表模型（SQLAlchemy 2）。"""
from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Enum, Index, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UTCDateTime


class RecordingStatus(str, enum.Enum):
    """录音六态。

    uploading    分片上传中
    uploaded     分片到齐并已入库
    transcribing 已交给转写（本单只推进到这一态，转写本身属 S5-SAI-025）
    transcribed  转写完成，保留期从此刻起算
    failed       合并后校验失败等不可恢复的上传失败
    deleted      已按保留期删除
    """

    uploading = "uploading"
    uploaded = "uploaded"
    transcribing = "transcribing"
    transcribed = "transcribed"
    failed = "failed"
    deleted = "deleted"


class SaiRecording(Base):
    __tablename__ = "sai_recording"

    # 统一七列
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    # 业务字段
    visit_id: Mapped[str] = mapped_column(String(64), nullable=False)
    object_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    duration_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    format: Mapped[str] = mapped_column(String(8), nullable=False)
    # 上传完成前未知，合并分片时回填
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[RecordingStatus] = mapped_column(
        Enum(RecordingStatus, name="sai_recording_status", native_enum=True, validate_strings=True),
        nullable=False,
        default=RecordingStatus.uploading,
    )
    retention_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    uploader_id: Mapped[str] = mapped_column(String(64), nullable=False)
    supervisor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        Index("ix_sai_recording_org_site_visit", "org_id", "site_id", "visit_id"),
        Index("ix_sai_recording_status_retention", "status", "retention_until"),
        Index("ix_sai_recording_uploader", "uploader_id"),
    )


class SaiRecordingPart(Base):
    """分片登记表：(upload_id, part_no) 唯一索引防重传。"""

    __tablename__ = "sai_recording_part"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    upload_id: Mapped[str] = mapped_column(String(64), nullable=False)
    part_no: Mapped[int] = mapped_column(Integer, nullable=False)
    recording_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    object_key: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)

    __table_args__ = (
        UniqueConstraint("upload_id", "part_no", name="uq_sai_recording_part_upload_part"),
        Index("ix_sai_recording_part_recording", "recording_id"),
    )


class CleanupLog(Base):
    """保留期清理日志表：每处理一条到期录音写一行。

    注意：本表的 `deleted_at` 表示**对象被删除的时刻**（result=ok 时非空），
    与其他业务表的软删除语义不同；清理日志是只追加表，不做软删除。
    """

    __tablename__ = "cleanup_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    recording_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    object_key: Mapped[str] = mapped_column(String(255), nullable=False)
    result: Mapped[str] = mapped_column(String(16), nullable=False)  # ok / failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_cleanup_log_recording", "recording_id"),
        Index("ix_cleanup_log_result", "result"),
    )
