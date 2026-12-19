"""录音上传、生命周期与预签名下载路由。"""
from __future__ import annotations

import hashlib
import math
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audio_format import HEADER_BYTES, UnsupportedFormatError, validate_format
from app.clock import now_utc
from app.config import Settings
from app.deps import get_bucket, get_current_user, get_db, get_iam, get_sessions, get_settings
from app.iam import IAMClient, UserContext, can_download
from app.models import RecordingStatus, SaiRecording, SaiRecordingPart
from app.presign import PresignError, PresignExpired, issue, verify
from app.storage import ObjectNotFound, PresignUnsupported, PrivateBucket
from app.upload_sessions import UploadSessionStore

router = APIRouter(prefix="/api/sai", tags=["sai-recordings"])

CONTENT_TYPES = {"m4a": "audio/mp4", "mp3": "audio/mpeg", "wav": "audio/wav", "aac": "audio/aac"}
DOWNLOADABLE = {RecordingStatus.uploaded, RecordingStatus.transcribing, RecordingStatus.transcribed}
ROLE_TRANSCRIBER = "sai_transcriber"


def _get_recording(db: Session, recording_id: str) -> SaiRecording:
    try:
        rec_uuid = uuid.UUID(recording_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="录音不存在") from exc
    rec = db.get(SaiRecording, rec_uuid)
    if rec is None or rec.deleted_at is not None:
        raise HTTPException(status_code=404, detail="录音不存在")
    return rec


def _close_parts(db: Session, upload_id: str, now) -> None:
    """上传会话结束后软删除分片登记行。"""
    rows = db.scalars(
        select(SaiRecordingPart).where(
            SaiRecordingPart.upload_id == upload_id,
            SaiRecordingPart.deleted_at.is_(None),
        )
    ).all()
    for row in rows:
        row.deleted_at = now
        row.updated_at = now
    db.commit()


@router.post(
    "/visits/{visit_id}/recordings",
    responses={
        200: {"description": "分片已接收，尚未到齐"},
        202: {"description": "全部分片到齐、对象已入库"},
        403: {"description": "上传会话不属于当前调用方"},
        413: {"description": "分片或整文件超过上限"},
        415: {"description": "文件头不是 m4a/mp3/wav/aac"},
        422: {"description": "时长越界或缺少 duration_sec"},
    },
)
async def upload_chunk(
    visit_id: str,
    chunk: UploadFile = File(...),
    chunk_index: int = Form(...),
    total_chunks: int = Form(...),
    upload_id: str | None = Form(default=None),
    duration_sec: int | None = Form(default=None),
    user: UserContext = Depends(get_current_user),
    iam: IAMClient = Depends(get_iam),
    settings: Settings = Depends(get_settings),
    bucket: PrivateBucket = Depends(get_bucket),
    sessions: UploadSessionStore = Depends(get_sessions),
    db: Session = Depends(get_db),
):
    """分片上传（每片 ≤ 5 MB，可断点续传）。全部分片到齐后合并入库，返回 202。"""
    if total_chunks < 1:
        raise HTTPException(status_code=400, detail="total_chunks 必须 ≥ 1")
    max_chunks = math.ceil(settings.max_recording_bytes / settings.chunk_bytes)
    if total_chunks > max_chunks:
        raise HTTPException(status_code=413, detail=f"分片数超过上限 {max_chunks}")
    if not 0 <= chunk_index < total_chunks:
        raise HTTPException(status_code=400, detail="chunk_index 越界")
    if not user.org_id or not user.site_id:
        raise HTTPException(status_code=400, detail="缺少 org_id / site_id 数据范围")

    data = await chunk.read()
    if len(data) > settings.chunk_bytes:
        raise HTTPException(status_code=413, detail=f"单个分片不得超过 {settings.chunk_bytes} 字节")
    if duration_sec is not None and not 0 < duration_sec <= settings.max_duration_sec:
        raise HTTPException(status_code=422, detail=f"时长必须在 1 ~ {settings.max_duration_sec} 秒之间")

    now = now_utc()
    if upload_id is None:
        if chunk_index != 0:
            raise HTTPException(status_code=400, detail="续传必须携带 upload_id")
        # 格式只看文件头前 12 字节，不看扩展名；不合格时**不落库**
        try:
            fmt = validate_format(data[:HEADER_BYTES], chunk.filename)
        except UnsupportedFormatError as exc:
            raise HTTPException(status_code=415, detail=exc.reason) from exc
        supervisors = sorted(iam.supervisors_of(user.user_id))
        recording = SaiRecording(
            org_id=user.org_id,
            site_id=user.site_id,
            visit_id=visit_id,
            object_key=f"{user.org_id}/{user.site_id}/{visit_id}/{uuid.uuid4()}",
            duration_sec=0,
            size_bytes=0,
            format=fmt,
            sha256=None,
            status=RecordingStatus.uploading,
            uploader_id=user.user_id,
            supervisor_id=supervisors[0] if supervisors else None,
            created_at=now,
            created_by=user.user_id,
            updated_at=now,
        )
        db.add(recording)
        db.commit()
        session = sessions.create(
            recording_id=str(recording.id),
            visit_id=visit_id,
            org_id=user.org_id,
            site_id=user.site_id,
            created_by=user.user_id,
            total_chunks=total_chunks,
            filename=chunk.filename or "",
            duration_sec=duration_sec,
        )
    else:
        session = sessions.load(upload_id)
        if session is None:
            raise HTTPException(status_code=404, detail="上传会话不存在")
        if (session.visit_id, session.org_id, session.site_id, session.created_by) != (
            visit_id,
            user.org_id,
            user.site_id,
            user.user_id,
        ):
            raise HTTPException(status_code=403, detail="上传会话不属于当前调用方")
        if session.total_chunks != total_chunks:
            raise HTTPException(status_code=400, detail="total_chunks 与会话不一致")
        if chunk_index == 0:
            try:
                validate_format(data[:HEADER_BYTES], chunk.filename or session.filename)
            except UnsupportedFormatError as exc:
                raise HTTPException(status_code=415, detail=exc.reason) from exc
        if duration_sec is not None:
            session.duration_sec = duration_sec
            sessions.save(session)

    # (upload_id, part_no) 唯一索引防重传：已登记的分片只做幂等确认
    existing_part = db.scalar(
        select(SaiRecordingPart).where(
            SaiRecordingPart.upload_id == session.upload_id,
            SaiRecordingPart.part_no == chunk_index,
            SaiRecordingPart.deleted_at.is_(None),
        )
    )
    if existing_part is not None:
        if existing_part.size_bytes != len(data):
            raise HTTPException(status_code=409, detail=f"分片 {chunk_index} 已存在且大小不一致")
        written = False
        session.received.add(chunk_index)
        sessions.save(session)
    else:
        written = sessions.put_chunk(session, chunk_index, data)
        db.add(
            SaiRecordingPart(
                org_id=user.org_id,
                site_id=user.site_id,
                created_at=now,
                created_by=user.user_id,
                updated_at=now,
                upload_id=session.upload_id,
                part_no=chunk_index,
                recording_id=uuid.UUID(session.recording_id),
                object_key=sessions.part_key(session.upload_id, chunk_index),
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
        )
        try:
            db.commit()
        except IntegrityError:
            # 并发下另一个请求已登记同一分片：按重传处理
            db.rollback()
            written = False

    if sessions.total_bytes(session) > settings.max_recording_bytes:
        raise HTTPException(status_code=413, detail=f"单文件不得超过 {settings.max_recording_bytes} 字节")

    if not sessions.is_complete(session):
        return {
            "upload_id": session.upload_id,
            "recording_id": session.recording_id,
            "status": RecordingStatus.uploading.value,
            "received_chunks": sorted(session.received),
            "total_chunks": session.total_chunks,
            "chunk_written": written,
            "completed": False,
        }

    if not session.duration_sec:
        raise HTTPException(status_code=422, detail="合并前必须提供 duration_sec")

    recording = db.get(SaiRecording, uuid.UUID(session.recording_id))
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir) / "assembled.bin"
        size, sha256, head = sessions.assemble(session, tmp_path)
        if size > settings.max_recording_bytes:
            raise HTTPException(status_code=413, detail=f"单文件不得超过 {settings.max_recording_bytes} 字节")
        try:
            fmt = validate_format(head[:HEADER_BYTES], session.filename)
        except UnsupportedFormatError as exc:
            recording.status = RecordingStatus.failed
            recording.updated_at = now_utc()
            db.commit()
            _close_parts(db, session.upload_id, now_utc())
            sessions.discard(session.upload_id)
            raise HTTPException(status_code=415, detail=exc.reason) from exc
        bucket.put_file(recording.object_key, tmp_path, content_type=CONTENT_TYPES[fmt])

    recording.format = fmt
    recording.sha256 = sha256
    recording.size_bytes = size
    recording.duration_sec = session.duration_sec
    recording.status = RecordingStatus.uploaded
    recording.updated_at = now_utc()
    db.commit()
    _close_parts(db, session.upload_id, now_utc())
    sessions.discard(session.upload_id)
    return JSONResponse(
        status_code=202,
        content={
            "upload_id": session.upload_id,
            "recording_id": session.recording_id,
            "status": recording.status.value,
            "object_key": recording.object_key,
            "size_bytes": recording.size_bytes,
            "sha256": recording.sha256,
            "format": recording.format,
            "duration_sec": recording.duration_sec,
            "completed": True,
        },
    )


@router.get("/visits/{visit_id}/recordings/uploads/{upload_id}")
def upload_status(
    visit_id: str,
    upload_id: str,
    user: UserContext = Depends(get_current_user),
    sessions: UploadSessionStore = Depends(get_sessions),
):
    """断点续传查询：返回已收到的分片下标。"""
    session = sessions.load(upload_id)
    if session is None:
        raise HTTPException(status_code=404, detail="上传会话不存在")
    if (session.visit_id, session.created_by) != (visit_id, user.user_id):
        raise HTTPException(status_code=403, detail="上传会话不属于当前调用方")
    return {
        "upload_id": session.upload_id,
        "recording_id": session.recording_id,
        "received_chunks": sorted(session.received),
        "total_chunks": session.total_chunks,
        "completed": sessions.is_complete(session),
    }


def _lifecycle_allowed(user: UserContext, rec: SaiRecording, iam: IAMClient) -> bool:
    if user.org_id != rec.org_id:
        return False
    if user.user_id in (rec.created_by, rec.uploader_id):
        return True
    if user.user_id in iam.supervisors_of(rec.uploader_id):
        return True
    return bool({"auditor", ROLE_TRANSCRIBER} & set(user.roles))


@router.post("/recordings/{recording_id}/transcribing")
def mark_transcribing(
    recording_id: str,
    user: UserContext = Depends(get_current_user),
    iam: IAMClient = Depends(get_iam),
    db: Session = Depends(get_db),
):
    """把录音交给转写（转写服务本身属于 S5-SAI-025，本单只推进状态）。"""
    rec = _get_recording(db, recording_id)
    if not _lifecycle_allowed(user, rec, iam):
        raise HTTPException(status_code=403, detail="无权推进该录音状态")
    if rec.status is not RecordingStatus.uploaded:
        raise HTTPException(status_code=409, detail=f"当前状态 {rec.status.value} 不能进入 transcribing")
    rec.status = RecordingStatus.transcribing
    rec.updated_at = now_utc()
    db.commit()
    return {"recording_id": str(rec.id), "status": rec.status.value}


@router.post("/recordings/{recording_id}/transcribed")
def mark_transcribed(
    recording_id: str,
    user: UserContext = Depends(get_current_user),
    iam: IAMClient = Depends(get_iam),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
):
    """转写完成回调（转写属于其他工单，此处为生命周期钩子）。

    转写完成后开始计算保留期：retention_until = now + SAI_RECORDING_RETENTION_DAYS。
    """
    rec = _get_recording(db, recording_id)
    if not _lifecycle_allowed(user, rec, iam):
        raise HTTPException(status_code=403, detail="无权标记转写完成")
    if rec.status is RecordingStatus.deleted:
        raise HTTPException(status_code=409, detail="录音已删除")
    now = now_utc()
    rec.status = RecordingStatus.transcribed
    rec.retention_until = now + timedelta(days=settings.retention_days)
    rec.updated_at = now
    db.commit()
    return {
        "recording_id": str(rec.id),
        "status": rec.status.value,
        "retention_until": rec.retention_until.isoformat(),
    }


@router.get(
    "/recordings/{recording_id}/download-url",
    responses={
        200: {"description": "10 分钟有效的预签名下载链接"},
        403: {"description": "非上传人/主管/审计，不生成 URL"},
        409: {"description": "当前状态不可下载"},
    },
)
def create_download_url(
    recording_id: str,
    user: UserContext = Depends(get_current_user),
    iam: IAMClient = Depends(get_iam),
    settings: Settings = Depends(get_settings),
    bucket: PrivateBucket = Depends(get_bucket),
    db: Session = Depends(get_db),
):
    """发放 10 分钟有效的预签名下载链接；仅上传人、其主管与审计角色。

    链接由对象存储服务签发（issued_by=storage）；本地桩不签发存储链接时退回接口内
    HMAC 令牌（issued_by=api，仅测试与本地开发）。无权访问时返回 403，且**不生成任何
    预签名 URL**。
    """
    rec = _get_recording(db, recording_id)
    if not can_download(user, recording=rec, iam=iam):
        raise HTTPException(status_code=403, detail="无权下载该录音")
    if rec.status not in DOWNLOADABLE:
        raise HTTPException(status_code=409, detail=f"当前状态 {rec.status.value} 不可下载")
    try:
        link = bucket.presign_get(rec.object_key, ttl_seconds=settings.presign_ttl_seconds)
        url, expires_at, issued_by = link.url, link.expires_at, link.issued_by
    except PresignUnsupported:
        token, expires_at = issue(
            settings.presign_secret,
            recording_id=str(rec.id),
            object_key=rec.object_key,
            user_id=user.user_id,
            ttl_seconds=settings.presign_ttl_seconds,
        )
        url, issued_by = f"/api/sai/recordings/{rec.id}/download?token={token}", "api"
    return {
        "recording_id": str(rec.id),
        "url": url,
        "expires_at": expires_at.isoformat(),
        "expires_in": settings.presign_ttl_seconds,
        "issued_by": issued_by,
    }


@router.get("/recordings/{recording_id}/download")
def download(
    recording_id: str,
    token: str = Query(...),
    settings: Settings = Depends(get_settings),
    bucket: PrivateBucket = Depends(get_bucket),
    db: Session = Depends(get_db),
):
    """校验预签名（HMAC + 过期时间）后回传对象内容。"""
    try:
        payload = verify(settings.presign_secret, token)
    except PresignExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except PresignError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if payload.get("r") != recording_id:
        raise HTTPException(status_code=403, detail="签名与录音不匹配")
    rec = _get_recording(db, recording_id)
    if rec.status is RecordingStatus.deleted:
        raise HTTPException(status_code=410, detail="录音已按保留期删除")
    try:
        data = bucket.get(rec.object_key)
    except ObjectNotFound as exc:
        raise HTTPException(status_code=404, detail="对象不存在") from exc
    return Response(content=data, media_type=CONTENT_TYPES.get(rec.format, "application/octet-stream"))
