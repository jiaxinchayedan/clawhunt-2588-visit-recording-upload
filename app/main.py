"""FastAPI 应用工厂。"""
from __future__ import annotations

from fastapi import FastAPI
from sqlalchemy import create_engine

from app.config import Settings, load_settings
from app.db import Base, make_session_factory
from app.iam import HeaderIAMStub
from app.routers import recordings
from app.storage import LocalPrivateBucket, PrivateBucket
from app.upload_sessions import UploadSessionStore


def create_app(
    settings: Settings | None = None,
    bucket: PrivateBucket | None = None,
    iam_factory=None,
    session_factory=None,
) -> FastAPI:
    settings = settings or load_settings()
    # 对接点：生产环境把 LocalPrivateBucket 换成客户自有云账号下的私有桶实现
    bucket = bucket or LocalPrivateBucket(
        root=settings.storage_local_root,
        bucket=settings.storage_bucket,
        sse=settings.storage_sse,
        public_read=settings.storage_public_read,
    )
    if session_factory is None:
        engine = create_engine(settings.database_url)
        Base.metadata.create_all(engine)
        session_factory = make_session_factory(engine)
    app = FastAPI(title="SAI 拜访录音", version="0.1.0")
    app.state.settings = settings
    app.state.bucket = bucket
    app.state.sessions = UploadSessionStore(bucket)
    app.state.iam_factory = iam_factory or (lambda headers: HeaderIAMStub(headers))
    app.state.session_factory = session_factory
    app.include_router(recordings.router)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    return app



_app = None


def __getattr__(name: str):
    """uvicorn app.main:app 时才真正构造应用，避免测试导入时创建目录与数据库。"""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
