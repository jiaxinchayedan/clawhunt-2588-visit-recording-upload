"""预签名下载测试（含验收标准 4）。"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.presign as presign_module
from app.models import RecordingStatus, SaiRecording
from tests.conftest import (
    AUDITOR,
    OTHER_ORG,
    STRANGER,
    SUPERVISOR,
    UPLOADER,
    USE_S3,
    auth,
    fetch_presigned,
    seed_recording,
    wav_bytes,
)

# S3 模式下链接由存储服务签发，签名篡改与过期由存储服务判定，见 tests/test_s3.py
LOCAL_TOKEN_ONLY = pytest.mark.skipif(USE_S3, reason="S3 模式下链接由存储服务签发，见 tests/test_s3.py")


def _seed(session_factory, bucket) -> str:
    return seed_recording(
        session_factory,
        bucket,
        object_key="org-1/site-1/visit-1/00000000-0000-4000-8000-0000000000ee",
        status=RecordingStatus.uploaded,
    )


def test_stranger_gets_403_without_presigned_fields(client: TestClient, session_factory, bucket):
    """验收标准 4：非上传人、非主管、非审计角色请求下载链接返回 403，且不生成 URL。"""
    rec_id = _seed(session_factory, bucket)
    resp = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(STRANGER))
    assert resp.status_code == 403, resp.text
    body = resp.json()
    assert "url" not in body and "token" not in resp.text and "expires_at" not in body


def test_other_org_user_gets_403(client: TestClient, session_factory, bucket):
    rec_id = _seed(session_factory, bucket)
    resp = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(OTHER_ORG))
    assert resp.status_code == 403, resp.text


def test_uploader_supervisor_auditor_allowed_with_ten_minute_ttl(client: TestClient, session_factory, bucket):
    rec_id = _seed(session_factory, bucket)
    for user_id in (UPLOADER, SUPERVISOR, AUDITOR):
        resp = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(user_id))
        assert resp.status_code == 200, (user_id, resp.text)
        body = resp.json()
        assert body["expires_in"] == 600
        assert body["issued_by"] == ("storage" if USE_S3 else "api")
        delta = (datetime.fromisoformat(body["expires_at"]) - datetime.now(timezone.utc)).total_seconds()
        assert 590 <= delta <= 610, (user_id, delta)


def test_presigned_url_downloads_object(client: TestClient, session_factory, bucket):
    rec_id = _seed(session_factory, bucket)
    url = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(UPLOADER)).json()["url"]
    resp = fetch_presigned(client, url)
    assert resp.status_code == 200, resp.text
    assert resp.content == wav_bytes()


@LOCAL_TOKEN_ONLY
def test_presigned_url_expires_after_ten_minutes(client: TestClient, session_factory, bucket, monkeypatch):
    rec_id = _seed(session_factory, bucket)
    url = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(UPLOADER)).json()["url"]
    later = datetime.now(timezone.utc) + timedelta(minutes=11)
    monkeypatch.setattr(presign_module, "now_utc", lambda: later)
    resp = client.get(url)
    assert resp.status_code == 410, resp.text


@LOCAL_TOKEN_ONLY
def test_tampered_token_rejected(client: TestClient, session_factory, bucket):
    rec_id = _seed(session_factory, bucket)
    url = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(UPLOADER)).json()["url"]
    tampered = url[:-4] + ("aaaa" if not url.endswith("aaaa") else "bbbb")
    resp = client.get(tampered)
    assert resp.status_code == 403, resp.text


def test_deleted_recording_cannot_get_url(client: TestClient, session_factory, bucket):
    rec_id = seed_recording(
        session_factory,
        bucket,
        object_key="org-1/site-1/visit-1/00000000-0000-4000-8000-0000000000ff",
        status=RecordingStatus.deleted,
        with_object=False,
    )
    resp = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(UPLOADER))
    assert resp.status_code == 409, resp.text


def test_transcribed_marks_retention_until(client: TestClient, session_factory, bucket):
    rec_id = _seed(session_factory, bucket)
    resp = client.post(f"/api/sai/recordings/{rec_id}/transcribed", headers=auth(UPLOADER))
    assert resp.status_code == 200, resp.text
    with session_factory() as session:
        rec = session.get(SaiRecording, uuid.UUID(rec_id))
        assert rec.status is RecordingStatus.transcribed
        delta = rec.retention_until - datetime.now(timezone.utc)
        assert timedelta(days=29, hours=23) < delta <= timedelta(days=30)
