"""分片上传与格式校验测试（含验收标准 1）。"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.audio_format import UnsupportedFormatError, detect_format, validate_format
from app.main import create_app
from app.models import RecordingStatus, SaiRecording, SaiRecordingPart
from tests.conftest import (
    ORG,
    SITE,
    UPLOADER,
    VISIT,
    aac_bytes,
    auth,
    m4a_bytes,
    mp3_bytes,
    upload,
    wav_bytes,
)

TXT_CONTENT = b"Hello, this is a plain text file pretending to be audio.\n" * 4


# ---- 文件头（magic bytes）判定：不看扩展名 ----


@pytest.mark.parametrize(
    "data,expected",
    [
        (wav_bytes(), "wav"),
        (mp3_bytes(), "mp3"),
        (b"\xFF\xFB\x90\x00" + b"\x00" * 32, "mp3"),
        (aac_bytes(), "aac"),
        (m4a_bytes(), "m4a"),
    ],
)
def test_detect_supported_headers(data, expected):
    assert detect_format(data) == expected


def test_detect_text_and_short_data():
    assert detect_format(b"just a plain text file, definitely not audio\n") is None
    assert detect_format(b"ab") is None


def test_extension_is_ignored():
    """扩展名不参与判定：txt 改名 mp3 仍被拒，wav 头改成 .txt 仍通过。"""
    with pytest.raises(UnsupportedFormatError):
        validate_format(TXT_CONTENT, "fake.mp3")
    assert validate_format(wav_bytes(), "note.txt") == "wav"


def test_txt_renamed_to_mp3_is_rejected_with_415(client: TestClient, session_factory):
    """验收标准 1：把 txt 文件改成 mp3 扩展名上传被拒绝，返回 415，且不产生录音记录。"""
    resp = client.post(
        f"/api/sai/visits/{VISIT}/recordings",
        files={"chunk": ("fake.mp3", TXT_CONTENT, "audio/mpeg")},
        data={"chunk_index": "0", "total_chunks": "1", "duration_sec": "60"},
        headers=auth(UPLOADER),
    )
    assert resp.status_code == 415, resp.text
    with session_factory() as session:
        assert session.scalars(select(SaiRecording)).all() == []


def test_real_mp3_returns_202_and_one_record(client: TestClient, session_factory):
    resp = upload(client, data=mp3_bytes(), filename="visit.mp3", duration_sec=120)[-1]
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["completed"] is True
    assert body["status"] == RecordingStatus.uploaded.value
    assert body["format"] == "mp3"
    with session_factory() as session:
        rows = session.scalars(select(SaiRecording)).all()
        assert len(rows) == 1
        assert rows[0].uploader_id == UPLOADER
        assert rows[0].supervisor_id is not None


def test_single_chunk_upload_completes(client: TestClient, bucket, session_factory):
    data = m4a_bytes()
    resp = upload(client, data=data, filename="visit.m4a", duration_sec=120)[-1]
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["size_bytes"] == len(data)
    assert body["sha256"] == hashlib.sha256(data).hexdigest()
    assert body["format"] == "m4a"
    assert bucket.get(body["object_key"]) == data

    with session_factory() as session:
        rec = session.get(SaiRecording, uuid.UUID(body["recording_id"]))
        assert rec.status is RecordingStatus.uploaded
        assert rec.duration_sec == 120
        assert rec.created_by == UPLOADER
        assert rec.org_id == ORG and rec.site_id == SITE


def test_object_key_has_no_names(client: TestClient):
    resp = upload(client, data=wav_bytes(), filename="张三-某某公司-拜访.wav")[-1]
    assert resp.status_code == 202, resp.text
    key = resp.json()["object_key"]
    assert re.fullmatch(rf"{ORG}/{SITE}/{VISIT}/[0-9a-f-]{{36}}", key), key
    assert "张三" not in key and "某某公司" not in key


def test_chunked_upload_can_resume(client: TestClient, bucket, session_factory):
    data = m4a_bytes() + b"\x00" * 3000
    chunk_size = 1024
    parts = [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)]

    first = client.post(
        f"/api/sai/visits/{VISIT}/recordings",
        files={"chunk": ("visit.m4a", parts[0], "application/octet-stream")},
        data={"chunk_index": "0", "total_chunks": str(len(parts)), "duration_sec": "90"},
        headers=auth(UPLOADER),
    )
    assert first.status_code == 200, first.text
    assert first.json()["completed"] is False
    upload_id = first.json()["upload_id"]

    status = client.get(
        f"/api/sai/visits/{VISIT}/recordings/uploads/{upload_id}", headers=auth(UPLOADER)
    )
    assert status.status_code == 200
    assert status.json()["received_chunks"] == [0]

    # 断点续传：重发第 0 片（幂等，不重复登记）
    again = client.post(
        f"/api/sai/visits/{VISIT}/recordings",
        files={"chunk": ("visit.m4a", parts[0], "application/octet-stream")},
        data={
            "chunk_index": "0",
            "total_chunks": str(len(parts)),
            "duration_sec": "90",
            "upload_id": upload_id,
        },
        headers=auth(UPLOADER),
    )
    assert again.status_code == 200
    assert again.json()["chunk_written"] is False

    last = None
    for index in range(1, len(parts)):
        last = client.post(
            f"/api/sai/visits/{VISIT}/recordings",
            files={"chunk": ("visit.m4a", parts[index], "application/octet-stream")},
            data={
                "chunk_index": str(index),
                "total_chunks": str(len(parts)),
                "duration_sec": "90",
                "upload_id": upload_id,
            },
            headers=auth(UPLOADER),
        )
    assert last.status_code == 202, last.text
    body = last.json()
    assert body["completed"] is True
    assert body["sha256"] == hashlib.sha256(data).hexdigest()
    assert bucket.get(body["object_key"]) == data

    with session_factory() as session:
        rows = session.scalars(
            select(SaiRecordingPart).where(SaiRecordingPart.upload_id == upload_id)
        ).all()
        assert len(rows) == len(parts)
        assert all(r.deleted_at is not None for r in rows)  # 会话结束后软删除


def test_part_unique_index_blocks_duplicate_registration(client: TestClient, session_factory):
    """(upload_id, part_no) 唯一索引：同一分片重复登记会撞唯一约束。"""
    data = m4a_bytes() + b"\x00" * 2000
    parts = [data[:1024], data[1024:]]
    first = client.post(
        f"/api/sai/visits/{VISIT}/recordings",
        files={"chunk": ("visit.m4a", parts[0], "application/octet-stream")},
        data={"chunk_index": "0", "total_chunks": "2", "duration_sec": "90"},
        headers=auth(UPLOADER),
    )
    upload_id = first.json()["upload_id"]
    with session_factory() as session:
        session.add(
            SaiRecordingPart(
                org_id=ORG,
                site_id=SITE,
                created_at=datetime.now(timezone.utc),
                created_by=UPLOADER,
                updated_at=datetime.now(timezone.utc),
                upload_id=upload_id,
                part_no=0,
                recording_id=uuid.UUID(first.json()["recording_id"]),
                object_key="dup",
                size_bytes=len(parts[0]),
                sha256="0" * 64,
            )
        )
        with pytest.raises(Exception):
            session.commit()
        session.rollback()


def test_oversized_chunk_rejected_with_413(settings, bucket, iam, session_factory):
    small = dataclasses.replace(settings, chunk_bytes=1024)
    client = TestClient(
        create_app(
            settings=small,
            bucket=bucket,
            iam_factory=lambda headers: iam,
            session_factory=session_factory,
        )
    )
    resp = client.post(
        f"/api/sai/visits/{VISIT}/recordings",
        files={"chunk": ("visit.m4a", m4a_bytes() + b"\x00" * 4096, "application/octet-stream")},
        data={"chunk_index": "0", "total_chunks": "1", "duration_sec": "60"},
        headers=auth(UPLOADER),
    )
    assert resp.status_code == 413, resp.text


def test_duration_over_180_minutes_rejected(client: TestClient):
    resp = client.post(
        f"/api/sai/visits/{VISIT}/recordings",
        files={"chunk": ("visit.m4a", m4a_bytes(), "application/octet-stream")},
        data={"chunk_index": "0", "total_chunks": "1", "duration_sec": str(180 * 60 + 1)},
        headers=auth(UPLOADER),
    )
    assert resp.status_code == 422, resp.text


def test_unknown_identity_rejected(client: TestClient):
    resp = client.post(
        f"/api/sai/visits/{VISIT}/recordings",
        files={"chunk": ("visit.m4a", m4a_bytes(), "application/octet-stream")},
        data={"chunk_index": "0", "total_chunks": "1", "duration_sec": "60"},
    )
    assert resp.status_code == 401


def test_status_advances_to_transcribing(client: TestClient, session_factory):
    body = upload(client, data=mp3_bytes(), filename="visit.mp3")[ -1].json()
    resp = client.post(f"/api/sai/recordings/{body['recording_id']}/transcribing", headers=auth(UPLOADER))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == RecordingStatus.transcribing.value
