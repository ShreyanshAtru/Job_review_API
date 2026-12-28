from io import BytesIO
import pytest

from botocore.exceptions import ClientError

from talent_api.core.config import Settings
from talent_api.services.storage_service import LocalObjectStorage, S3ObjectStorage, build_storage


class _FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        self.objects[(Bucket, Key)] = (Body, ContentType)

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        data, content_type = self.objects[(Bucket, Key)]
        return {"Body": BytesIO(data), "ContentType": content_type}

    def head_object(self, *, Bucket: str, Key: str) -> dict:
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        data, _ = self.objects[(Bucket, Key)]
        return {"ContentLength": len(data)}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.objects.pop((Bucket, Key), None)


def test_local_object_storage_roundtrip_and_path_traversal_guard(tmp_path) -> None:
    storage = LocalObjectStorage(tmp_path)
    storage.put_bytes("resumes/1/abc.pdf", b"%PDF-test", "application/pdf")
    assert storage.exists("resumes/1/abc.pdf")
    assert storage.size_bytes("resumes/1/abc.pdf") == 9
    assert storage.get_bytes("resumes/1/abc.pdf") == b"%PDF-test"

    temp_key = storage.put_temp_bytes("JD Fetch", ".json", b"{}", "application/json")
    assert temp_key.startswith("temp/jdfetch/")
    assert temp_key.endswith(".json")
    assert storage.get_bytes(temp_key) == b"{}"

    storage.delete("resumes/1/abc.pdf")
    assert not storage.exists("resumes/1/abc.pdf")

    with pytest.raises(ValueError, match="Unsafe storage key"):
        storage.put_bytes("../escape.pdf", b"nope")


def test_s3_object_storage_roundtrip_and_temp_prefix() -> None:
    fake_client = _FakeS3Client()
    storage = S3ObjectStorage(
        bucket_name="talentdesk-bucket",
        endpoint_url="https://fly.storage.tigris.dev",
        access_key_id="ak",
        secret_access_key="sk",
        region_name="auto",
        client=fake_client,
    )

    storage.put_bytes("resumes/42/doc.pdf", b"%PDF-cloud", "application/pdf")
    assert storage.exists("resumes/42/doc.pdf")
    assert storage.size_bytes("resumes/42/doc.pdf") == 10
    assert storage.get_bytes("resumes/42/doc.pdf") == b"%PDF-cloud"

    temp_key = storage.put_temp_bytes("cron_export", "csv", b"a,b\n1,2", "text/csv")
    assert temp_key.startswith("temp/cron_export/")
    assert temp_key.endswith(".csv")
    assert storage.get_bytes(temp_key) == b"a,b\n1,2"

    storage.delete("resumes/42/doc.pdf")
    assert not storage.exists("resumes/42/doc.pdf")
    with pytest.raises(FileNotFoundError):
        storage.get_bytes("resumes/42/doc.pdf")

    with pytest.raises(ValueError, match="Unsafe storage key"):
        storage.put_bytes("resumes/../../secret", b"nope")


def test_build_storage_selects_local_or_tigris_from_settings(monkeypatch) -> None:
    for var in ("BUCKET_NAME", "AWS_ENDPOINT_URL_S3", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(var, "")
    local_cfg = Settings(_env_file=None)
    assert isinstance(build_storage(local_cfg), LocalObjectStorage)

    monkeypatch.setenv("BUCKET_NAME", "talentdesk-prod")
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "https://fly.storage.tigris.dev")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "tid_test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "tsec_test")
    monkeypatch.setenv("AWS_REGION", "auto")
    s3_cfg = Settings(_env_file=None)
    assert s3_cfg.s3_configured is True
    assert isinstance(build_storage(s3_cfg), S3ObjectStorage)
