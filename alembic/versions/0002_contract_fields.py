"""补齐合同字段：uploader_id / supervisor_id、六态、sai_recording_part、cleanup_log

Revision ID: 0002_contract_fields
Revises: 0001_sai_recording
Create Date: 2026-12-13

目标数据库：PostgreSQL 16。已在 PostgreSQL 16.16 的空库上实跑
（见 evidence-server/01_pg16_alembic_upgrade_head.log）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_contract_fields"
down_revision = "0001_sai_recording"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 六态：新增 failed
    op.execute("ALTER TYPE sai_recording_status ADD VALUE IF NOT EXISTS 'failed'")

    # 2) 上传人与主管
    op.add_column("sai_recording", sa.Column("uploader_id", sa.String(length=64), nullable=True))
    op.add_column("sai_recording", sa.Column("supervisor_id", sa.String(length=64), nullable=True))
    op.execute("UPDATE sai_recording SET uploader_id = created_by WHERE uploader_id IS NULL")
    op.alter_column("sai_recording", "uploader_id", nullable=False)
    op.create_index("ix_sai_recording_uploader", "sai_recording", ["uploader_id"])

    # 3) 分片登记表：(upload_id, part_no) 唯一索引防重传
    op.create_table(
        "sai_recording_part",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("upload_id", sa.String(length=64), nullable=False),
        sa.Column("part_no", sa.Integer(), nullable=False),
        sa.Column("recording_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("object_key", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.UniqueConstraint("upload_id", "part_no", name="uq_sai_recording_part_upload_part"),
    )
    op.create_index("ix_sai_recording_part_recording", "sai_recording_part", ["recording_id"])

    # 4) 清理日志表（deleted_at 表示对象被删除的时刻）
    op.create_table(
        "cleanup_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recording_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("object_key", sa.String(length=255), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_cleanup_log_recording", "cleanup_log", ["recording_id"])
    op.create_index("ix_cleanup_log_result", "cleanup_log", ["result"])


def downgrade() -> None:
    op.drop_index("ix_cleanup_log_result", table_name="cleanup_log")
    op.drop_index("ix_cleanup_log_recording", table_name="cleanup_log")
    op.drop_table("cleanup_log")
    op.drop_index("ix_sai_recording_part_recording", table_name="sai_recording_part")
    op.drop_table("sai_recording_part")
    op.drop_index("ix_sai_recording_uploader", table_name="sai_recording")
    op.drop_column("sai_recording", "supervisor_id")
    op.drop_column("sai_recording", "uploader_id")
    # PostgreSQL 不支持删除枚举值，failed 保留
