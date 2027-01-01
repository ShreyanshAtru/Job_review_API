from functools import lru_cache
from pathlib import Path
from sqlalchemy.engine import make_url

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Talent Resume API"
    app_version: str = "0.1.0"
    environment: str = "development"
    database_url: str = "postgresql+asyncpg://resume_app:resume_app@localhost:5432/resume_app"
    database_url_unpooled: str | None = Field(default=None, validation_alias="DATABASE_URL_UNPOOLED")
    redis_url: str = "redis://localhost:6379/0"
    jina_api_key: str | None = None
    jina_embedding_model: str = "jina-embeddings-v3"
    jina_embedding_dimensions: int = 1024
    llm_api_key: str | None = Field(default=None, validation_alias="LLM_API_KEY")
    puter_auth_token: str | None = Field(default=None, validation_alias="PUTER_AUTH_TOKEN")
    llm_base_url: str = "https://api.bazaarlink.ai/v1"
    llm_model: str = "qwen/qwen3.7-flash:free"
    llm_timeout_seconds: float = 45.0
    llm_extract_personal_details: bool = True
    score_v2_enabled: bool = Field(default=True, validation_alias="SCORE_V2_ENABLED")
    jwt_signing_key: str = Field(
        default="local-development-only-change-before-deploying",
        validation_alias="DJANGO_SECRET_KEY",
    )
    jwt_algorithm: str = "HS256"
    max_upload_bytes: int = 10 * 1024 * 1024
    resume_storage_dir: Path = Path("private_uploads")
    # Tigris / S3-compatible object storage (optional locally; required on Render).
    aws_endpoint_url_s3: str | None = Field(default=None, validation_alias="AWS_ENDPOINT_URL_S3")
    aws_access_key_id: str | None = Field(default=None, validation_alias="AWS_ACCESS_KEY_ID")
    aws_secret_access_key: str | None = Field(default=None, validation_alias="AWS_SECRET_ACCESS_KEY")
    aws_region: str = Field(default="auto", validation_alias="AWS_REGION")
    bucket_name: str | None = Field(default=None, validation_alias="BUCKET_NAME")

    @property
    def s3_configured(self) -> bool:
        return all(
            (value or "").strip()
            for value in (
                self.bucket_name,
                self.aws_access_key_id,
                self.aws_secret_access_key,
                self.aws_endpoint_url_s3,
            )
        )

    @field_validator("database_url", mode="before")
    @classmethod
    def use_asyncpg_driver(cls, value: str) -> str:
        if not value.startswith(("postgresql://", "postgresql+asyncpg://")):
            return value
        url = make_url(value)
        query = dict(url.query)
        sslmode = query.pop("sslmode", None)
        query.pop("channel_binding", None)
        if sslmode and "ssl" not in query:
            query["ssl"] = sslmode
        return url.set(drivername="postgresql+asyncpg", query=query).render_as_string(hide_password=False)

    @field_validator("database_url_unpooled", mode="before")
    @classmethod
    def use_asyncpg_driver_for_migrations(cls, value: str | None) -> str | None:
        if value and value.startswith(("postgresql://", "postgresql+asyncpg://")):
            return cls.use_asyncpg_driver(value)
        return value

    @model_validator(mode="after")
    def require_production_secret(self) -> "Settings":
        # Treat blank strings from Compose defaults as unset and fall back to PUTER_AUTH_TOKEN.
        cleaned_llm = (self.llm_api_key or "").strip()
        cleaned_puter = (self.puter_auth_token or "").strip()
        self.llm_api_key = cleaned_llm or cleaned_puter or None
        self.aws_endpoint_url_s3 = (self.aws_endpoint_url_s3 or "").strip() or None
        self.aws_access_key_id = (self.aws_access_key_id or "").strip() or None
        self.aws_secret_access_key = (self.aws_secret_access_key or "").strip() or None
        self.bucket_name = (self.bucket_name or "").strip() or None
        self.aws_region = (self.aws_region or "auto").strip() or "auto"
        if self.environment == "production" and self.jwt_signing_key == "local-development-only-change-before-deploying":
            raise ValueError("DJANGO_SECRET_KEY must be set in production.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
