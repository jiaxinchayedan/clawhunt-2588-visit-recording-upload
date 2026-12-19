"""真实 S3 兼容服务上的行为（设置 SAI_TEST_STORAGE_* 后才运行）。

覆盖：上传开启服务端加密、下载链接由存储服务签发且 10 分钟有效、签名被篡改或过期后
由存储服务拒绝、桶非公开读、删除对象。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.models import RecordingStatus
from app.storage import BucketPublicReadForbidden, ObjectNotFound, S3PrivateBucket
from tests.conftest import (
    STORAGE_REGION,
    STORAGE_SSE,
    TEST_STORAGE_ENDPOINT,
    UPLOADER,
    USE_S3,
    auth,
    s3_admin_client,
    seed_recording,
    upload,
    wav_bytes,
)

pytestmark = pytest.mark.skipif(not USE_S3, reason="未设置 SAI_TEST_STORAGE_ENDPOINT，跳过真实对象存储用例")

KEY = "org-1/site-1/visit-1/00000000-0000-4000-8000-0000000000s3"


def _s3_kwargs(bucket_name: str) -> dict:
    return {
        "endpoint": TEST_STORAGE_ENDPOINT,
        "access_key": os.environ["SAI_TEST_STORAGE_ACCESS_KEY"],
        "secret_key": os.environ["SAI_TEST_STORAGE_SECRET_KEY"],
        "bucket": bucket_name,
        "region": STORAGE_REGION,
        "sse": STORAGE_SSE,
    }


def test_uploaded_object_is_server_side_encrypted(client, bucket):
    resp = upload(client, data=wav_bytes(), filename="visit.wav", duration_sec=60)[-1]
    assert resp.status_code == 202, resp.text
    meta = bucket.head(resp.json()["object_key"])
    assert meta is not None
    assert meta.sse == "AES256"  # 存储服务回报的加密方式，不是本地请求值


def test_presigned_url_is_issued_by_storage_and_downloads_object(client, session_factory, bucket):
    rec_id = seed_recording(session_factory, bucket, object_key=KEY, status=RecordingStatus.uploaded)
    body = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(UPLOADER)).json()
    assert body["issued_by"] == "storage"
    assert body["expires_in"] == 600
    parsed = urlparse(body["url"])
    assert parsed.netloc == urlparse(TEST_STORAGE_ENDPOINT).netloc
    query = parse_qs(parsed.query)
    assert query["X-Amz-Expires"] == ["600"]
    assert "X-Amz-Signature" in query
    resp = httpx.get(body["url"], timeout=30)
    assert resp.status_code == 200
    assert resp.content == wav_bytes()


def test_tampered_presigned_url_is_rejected_by_storage(client, session_factory, bucket):
    rec_id = seed_recording(session_factory, bucket, object_key=KEY, status=RecordingStatus.uploaded)
    url = client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(UPLOADER)).json()["url"]
    signature = parse_qs(urlparse(url).query)["X-Amz-Signature"][0]
    tampered = url.replace(signature, ("0" if signature[0] != "0" else "1") + signature[1:])
    resp = httpx.get(tampered, timeout=30)
    assert resp.status_code == 403


def test_expired_presigned_url_is_rejected_by_storage(bucket):
    bucket.put(KEY, wav_bytes())
    link = bucket.presign_get(KEY, ttl_seconds=1)
    assert httpx.get(link.url, timeout=30).status_code == 200
    time.sleep(2.5)
    assert httpx.get(link.url, timeout=30).status_code == 403


def test_unsigned_request_is_rejected(bucket, s3_bucket_name):
    """桶不是公开读：不带签名的直连请求被存储服务拒绝。"""
    bucket.put(KEY, wav_bytes())
    resp = httpx.get(f"{TEST_STORAGE_ENDPOINT.rstrip('/')}/{s3_bucket_name}/{KEY}", timeout=30)
    assert resp.status_code == 403


def test_delete_removes_object_and_second_delete_raises(bucket):
    bucket.put(KEY, wav_bytes())
    bucket.delete(KEY)
    assert bucket.head(KEY) is None
    with pytest.raises(ObjectNotFound):
        bucket.delete(KEY)


def test_public_read_policy_is_refused():
    """桶策略放开公开读时，客户端拒绝启动。"""
    admin = s3_admin_client()
    name = f"sai-test-public-{uuid.uuid4().hex[:8]}"
    admin.create_bucket(Bucket=name)
    try:
        admin.put_bucket_policy(
            Bucket=name,
            Policy=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Principal": "*",
                            "Action": ["s3:GetObject"],
                            "Resource": [f"arn:aws:s3:::{name}/*"],
                        }
                    ],
                }
            ),
        )
        with pytest.raises(BucketPublicReadForbidden):
            S3PrivateBucket(**_s3_kwargs(name))
    finally:
        admin.delete_bucket_policy(Bucket=name)
        admin.delete_bucket(Bucket=name)
