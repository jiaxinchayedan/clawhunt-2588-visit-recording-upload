"""桶接口测试：与后端无关的协议行为 + 本地桩的细节 + 删除失败注入。"""
from __future__ import annotations

import pytest

from app.storage import (
    BucketPublicReadForbidden,
    ClientError,
    LocalPrivateBucket,
    ObjectNotFound,
    PresignUnsupported,
    StorageError,
)
from tests.conftest import DeleteFailureBucket


def test_put_head_get_delete_roundtrip(bucket):
    meta = bucket.put("org-1/site-1/visit-1/obj", b"payload")
    assert meta.size_bytes == 7
    assert meta.sse == "AES256"
    head = bucket.head("org-1/site-1/visit-1/obj")
    assert head is not None and head.sha256 == meta.sha256 and head.sse == "AES256"
    assert bucket.get("org-1/site-1/visit-1/obj") == b"payload"
    bucket.delete("org-1/site-1/visit-1/obj")
    assert bucket.head("org-1/site-1/visit-1/obj") is None
    with pytest.raises(ObjectNotFound):
        bucket.get("org-1/site-1/visit-1/obj")


def test_public_read_bucket_refused(tmp_path):
    with pytest.raises(BucketPublicReadForbidden):
        LocalPrivateBucket(root=tmp_path, bucket="b", public_read=True)


def test_object_key_traversal_refused(bucket):
    with pytest.raises(StorageError):
        bucket.put("../escape", b"x")


def test_local_stub_does_not_issue_storage_links(local_bucket: LocalPrivateBucket):
    with pytest.raises(PresignUnsupported):
        local_bucket.presign_get("org-1/site-1/visit-1/obj", ttl_seconds=600)


def test_delete_failure_injection_raises_client_error(tmp_path):
    stub = DeleteFailureBucket(LocalPrivateBucket(root=tmp_path, bucket="b"), fail_on_call=2)
    stub.put("k1", b"1")
    stub.put("k2", b"2")
    stub.delete("k1")
    with pytest.raises(ClientError) as exc:
        stub.delete("k2")
    assert exc.value.response["Error"]["Code"] == "AccessDenied"
    assert exc.value.operation_name == "DeleteObject"
