from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Talent Resume API"
    app_version: str = "0.1.0"
    environment: str = "development"
    database_url: str = "postgresql+asyncpg://resume_app:resume_app@localhost:5432/resume_app"
    redis_url: str = "redis://localhost:6379/0"
    jwt_signing_key: str = Field(
        default="local-development-only-change-before-deploying",
        validation_alias="DJANGO_SECRET_KEY",
    )
    jwt_algorithm: str = "HS256"
    max_upload_bytes: int = 10 * 1024 * 1024
    resume_storage_dir: Path = Path("private_uploads")

    @model_validator(mode="after")
    def require_production_secret(self) -> "Settings":
        if self.environment == "production" and self.jwt_signing_key == "local-development-only-change-before-deploying":
            raise ValueError("DJANGO_SECRET_KEY must be set in production.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
