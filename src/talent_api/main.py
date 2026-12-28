from contextlib import asynccontextmanager
import logging
import sys

from fastapi import FastAPI

from talent_api.api.health import router as health_router
from talent_api.api.v1.routes import router as v1_router
from talent_api.core.config import get_settings
from talent_api.db import engine


def _configure_logging() -> None:
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    for logger_name in ("talent_api", "shared"):
        app_logger = logging.getLogger(logger_name)
        app_logger.setLevel(logging.INFO)
        if not any(getattr(handler, "_talent_cli_handler", False) for handler in app_logger.handlers):
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(formatter)
            handler._talent_cli_handler = True  # type: ignore[attr-defined]
            app_logger.addHandler(handler)
        app_logger.propagate = False
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


_configure_logging()
logger = logging.getLogger("talent_api.main")
settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info(
        "API startup | env=%s storage=%s bucket=%s jina_configured=%s llm_configured=%s llm_model=%s llm_base_url=%s",
        settings.environment,
        "tigris_s3" if settings.s3_configured else "local",
        settings.bucket_name or "-",
        bool(settings.jina_api_key),
        bool(settings.llm_api_key),
        settings.llm_model,
        settings.llm_base_url,
    )
    yield
    await engine.dispose()


app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)
app.include_router(health_router)
app.include_router(v1_router, prefix="/api/v1")
