"""创建 sai_recording 表

Revision ID: 0001_sai_recording
Revises:
Create Date: 2026-12-13

目标数据库：PostgreSQL 16。已在 PostgreSQL 16.16 的空库上实跑
（见 evidence-server/01_pg16_alembic_upgrade_head.log）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_sai_recording"
down_revision = None
branch_labels = None
depends_on = None

STATUS = postgresql.ENUM(
    "uploading",
    "uploaded",
    "transcribing",
    "transcribed",
    "deleted",
    name="sai_recording_status",
)


def upgrade() -> None:
    # 枚举类型由 create_table 一并创建，不再单独 CREATE TYPE（否则离线/在线都会重复）
    op.create_table(
        "sai_recording",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("visit_id", sa.String(length=64), nullable=False),
        sa.Column("object_key", sa.String(length=255), nullable=False),
        sa.Column("duration_sec", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("format", sa.String(length=8), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("status", STATUS, nullable=False, server_default="uploading"),
        sa.Column("retention_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_sai_recording_org_site_visit",
        "sai_recording",
        ["org_id", "site_id", "visit_id"],
    )
    op.create_index(
        "ix_sai_recording_status_retention",
        "sai_recording",
        ["status", "retention_until"],
    )
    op.create_unique_constraint("uq_sai_recording_object_key", "sai_recording", ["object_key"])


def downgrade() -> None:
    op.drop_constraint("uq_sai_recording_object_key", "sai_recording", type_="unique")
    op.drop_index("ix_sai_recording_status_retention", table_name="sai_recording")
    op.drop_index("ix_sai_recording_org_site_visit", table_name="sai_recording")
    op.drop_table("sai_recording")
    STATUS.drop(op.get_bind(), checkfirst=True)
