"""Object storage behind an interface.

Ingestion stores raw PDFs in object storage. Two implementations back the same
``ObjectStorage`` protocol: ``S3Storage`` (AWS or an S3-compatible endpoint such
as the docker-compose minio) and ``FilesystemStorage`` (a local directory) so
local dev and tests need no AWS. ``get_storage`` picks one from settings.
"""

import pathlib
from typing import Protocol

from app.config import Settings, get_settings


class ObjectStorage(Protocol):
    """A flat key -> bytes blob store."""

    def put(self, key: str, data: bytes) -> None: ...

    def get(self, key: str) -> bytes: ...


class FilesystemStorage:
    """Stores blobs under a local directory, one file per key.

    Keys may contain ``/``; they map to nested directories under ``root``.
    """

    def __init__(self, root: str) -> None:
        self._root = pathlib.Path(root)

    def _path(self, key: str) -> pathlib.Path:
        # Resolve and confirm the key stays inside root (block path traversal).
        path = (self._root / key).resolve()
        root = self._root.resolve()
        if root not in path.parents and path != root:
            raise ValueError(f"key escapes storage root: {key!r}")
        return path

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()


class S3Storage:
    """Stores blobs in an S3 bucket via boto3.

    Works against AWS S3 or any S3-compatible endpoint (minio) via
    ``s3_endpoint``. boto3 is imported lazily so the filesystem backend and the
    test suite need neither boto3 nor AWS credentials.
    """

    def __init__(self, settings: Settings) -> None:
        import boto3

        self._bucket = settings.s3_bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint or None,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
        )

    def put(self, key: str, data: bytes) -> None:
        self._client.put_object(Bucket=self._bucket, Key=key, Body=data)

    def get(self, key: str) -> bytes:
        resp = self._client.get_object(Bucket=self._bucket, Key=key)
        return resp["Body"].read()


def get_storage() -> ObjectStorage:
    """Builds the storage backend named by ``settings.storage_backend``."""
    settings = get_settings()
    if settings.storage_backend == "s3":
        return S3Storage(settings)
    return FilesystemStorage(settings.local_storage_dir)
