"""FastAPI 依赖：从 app.state 取配置、存储、IAM 与数据库会话。"""
from __future__ import annotations

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import Settings
from app.iam import IAMClient, UserContext
from app.storage import PrivateBucket
from app.upload_sessions import UploadSessionStore


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_bucket(request: Request) -> PrivateBucket:
    return request.app.state.bucket


def get_sessions(request: Request) -> UploadSessionStore:
    return request.app.state.sessions


def get_iam(request: Request) -> IAMClient:
    return request.app.state.iam_factory(request.headers)


def get_db(request: Request):
    session_factory = request.app.state.session_factory
    session: Session = session_factory()
    try:
        yield session
    finally:
        session.close()


def get_current_user(
    iam: IAMClient = Depends(get_iam),
    x_user_id: str | None = Header(default=None),
) -> UserContext:
    user = iam.get_user(x_user_id or "")
    if user is None:
        raise HTTPException(status_code=401, detail="未识别到调用身份")
    return user
