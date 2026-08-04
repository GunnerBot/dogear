"""Application configuration, loaded from environment via pydantic-settings."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Env-driven settings. See .env.example for the full list."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"

    database_url: str = "postgresql+psycopg://dogear:dogear@localhost:5432/dogear"

    # Postgres connection pool per process. N ingestion workers plus the api all
    # share one Postgres (~100 connections by default), so cap each process:
    # pool_size steady + max_overflow burst. Bump down if you scale workers high,
    # up if a single process needs more concurrency. Ignored on SQLite (tests).
    db_pool_size: int = 5
    db_max_overflow: int = 10

    # Object storage backend: "local" (filesystem, default so dev needs no AWS)
    # or "s3" (AWS or an S3-compatible endpoint such as minio).
    storage_backend: str = "local"
    local_storage_dir: str = "/tmp/dogear-storage"

    # S3-compatible object store (minio locally); used when storage_backend=s3.
    s3_endpoint: str = "http://localhost:9000"
    s3_bucket: str = "dogear-documents"
    s3_access_key: str = "dogear"
    s3_secret_key: str = "dogear-secret"

    # dogear-engine base URL; the worker POSTs PDFs to {engine_url}/index.
    engine_url: str = "http://localhost:8000"

    # Per-call engine HTTP timeouts (seconds). Indexing is a background job that
    # builds the TOC tree via multiple LLM calls, so a 90-page PDF takes minutes;
    # give it a generous ceiling. Retrieval is on the interactive chat path, so
    # keep it tight. ponytail: long index timeout means one genuine hang wastes
    # ~600s per retry - max_ingestion_attempts stays low on purpose.
    engine_index_timeout: float = 600.0
    engine_retrieve_timeout: float = 90.0

    # Browser origins allowed to call the API (the dogear-web dev server).
    cors_origins: list[str] = ["http://localhost:5173"]

    # Ingestion retries before a job (and its document) is marked failed.
    max_ingestion_attempts: int = 3


@lru_cache
def get_settings() -> Settings:
    return Settings()
