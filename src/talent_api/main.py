from contextlib import asynccontextmanager

from fastapi import FastAPI

from talent_api.api.health import router as health_router
from talent_api.api.v1.routes import router as v1_router
from talent_api.core.config import get_settings
from talent_api.db import engine

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)
app.include_router(health_router)
app.include_router(v1_router, prefix="/api/v1")
