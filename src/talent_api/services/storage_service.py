"""Storage abstraction supporting Tigris (S3-compatible) and local disk fallback.

- Uses Tigris/S3 when BUCKET_NAME, AWS_ENDPOINT_URL_S3, AWS_ACCESS_KEY_ID, and
  AWS_SECRET_ACCESS_KEY are configured (recommended on Render).
- Falls back to local disk under settings.resume_storage_dir for local dev & tests.
- Includes put_temp_bytes() under the `temp/` prefix so upcoming cron jobs can
  rely on Tigris bucket lifecycle expiration rules.
"""

import logging
from pathlib import Path
from typing import Protocol
import uuid

from talent_api.core.config import Settings

logger = logging.getLogger(__name__)


class ObjectStorage(Protocol):
    backend_name: str

    def put_bytes(self, key: str, content: bytes, content_type: str = "application/octet-stream") -> None: ...

    def get_bytes(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def size_bytes(self, key: str) -> int: ...

    def delete(self, key: str) -> None: ...

    def put_temp_bytes(
        self,
        namespace: str,
        suffix: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> str: ...


def _temp_key(namespace: str, suffix: str) -> str:
    safe_ns = "".join(ch for ch in namespace.strip().lower() if ch.isalnum() or ch in {"-", "_"}) or "default"
    clean_suffix = suffix if suffix.startswith(".") else f".{suffix}" if suffix else ""
    return f"temp/{safe_ns}/{uuid.uuid4().hex}{clean_suffix}"


class LocalObjectStorage:
    backend_name = "local"

    def __init__(self, root_dir: Path) -> None:
        self._root = root_dir.resolve()

    def _safe_path(self, key: str) -> Path:
        normalized = key.lstrip("/")
        path = (self._root / normalized).resolve()
        if path == self._root or self._root not in path.parents:
            raise ValueError("Unsafe storage key.")
        return path

    def put_bytes(self, key: str, content: bytes, content_type: str = "application/octet-stream") -> None:
        path = self._safe_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def get_bytes(self, key: str) -> bytes:
        path = self._safe_path(key)
        if not path.is_file():
            raise FileNotFoundError(key)
        return path.read_bytes()

    def exists(self, key: str) -> bool:
        try:
            return self._safe_path(key).is_file()
        except ValueError:
            return False

    def size_bytes(self, key: str) -> int:
        try:
            path = self._safe_path(key)
            return path.stat().st_size if path.is_file() else 0
        except ValueError:
            return 0

    def delete(self, key: str) -> None:
        try:
            self._safe_path(key).unlink(missing_ok=True)
        except ValueError:
            return

    def put_temp_bytes(
        self,
        namespace: str,
        suffix: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        key = _temp_key(namespace, suffix)
        self.put_bytes(key, content, content_type=content_type)
        return key


class S3ObjectStorage:
    """S3-compatible object storage client tuned for Tigris Data."""

    backend_name = "tigris_s3"

    def __init__(
        self,
        *,
        bucket_name: str,
        endpoint_url: str,
        access_key_id: str,
        secret_access_key: str,
        region_name: str = "auto",
        client=None,
    ) -> None:
        self._bucket = bucket_name
        if client is not None:
            self._client = client
        else:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=access_key_id,
                aws_secret_access_key=secret_access_key,
                region_name=region_name,
                config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
            )

    @staticmethod
    def _clean_key(key: str) -> str:
        clean = key.lstrip("/")
        if not clean or ".." in Path(clean).parts:
            raise ValueError("Unsafe storage key.")
        return clean

    def put_bytes(self, key: str, content: bytes, content_type: str = "application/octet-stream") -> None:
        clean_key = self._clean_key(key)
        self._client.put_object(
            Bucket=self._bucket,
            Key=clean_key,
            Body=content,
            ContentType=content_type,
        )
        logger.info("Storage put ok | backend=%s key=%s bytes=%d", self.backend_name, clean_key, len(content))

    def get_bytes(self, key: str) -> bytes:
        from botocore.exceptions import ClientError

        clean_key = self._clean_key(key)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=clean_key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise FileNotFoundError(clean_key) from exc
            raise
        body = response["Body"].read()
        logger.info("Storage get ok | backend=%s key=%s bytes=%d", self.backend_name, clean_key, len(body))
        return body

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            clean_key = self._clean_key(key)
            self._client.head_object(Bucket=self._bucket, Key=clean_key)
            return True
        except (ValueError, ClientError):
            return False

    def size_bytes(self, key: str) -> int:
        from botocore.exceptions import ClientError

        try:
            clean_key = self._clean_key(key)
            response = self._client.head_object(Bucket=self._bucket, Key=clean_key)
            return int(response.get("ContentLength", 0))
        except (ValueError, ClientError):
            return 0

    def delete(self, key: str) -> None:
        clean_key = self._clean_key(key)
        self._client.delete_object(Bucket=self._bucket, Key=clean_key)
        logger.info("Storage delete ok | backend=%s key=%s", self.backend_name, clean_key)

    def put_temp_bytes(
        self,
        namespace: str,
        suffix: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        key = _temp_key(namespace, suffix)
        self.put_bytes(key, content, content_type=content_type)
        return key


def build_storage(settings: Settings) -> ObjectStorage:
    if settings.s3_configured:
        return S3ObjectStorage(
            bucket_name=settings.bucket_name or "",
            endpoint_url=settings.aws_endpoint_url_s3 or "",
            access_key_id=settings.aws_access_key_id or "",
            secret_access_key=settings.aws_secret_access_key or "",
            region_name=settings.aws_region,
        )
    return LocalObjectStorage(settings.resume_storage_dir)
