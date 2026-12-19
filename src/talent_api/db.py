from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from talent_api.core.config import get_settings
from talent_api.persistence.base import Base
from talent_api.persistence import models as _models  # noqa: F401

settings = get_settings()
engine = create_async_engine(settings.database_url, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session():
    async with AsyncSessionLocal() as session:
        yield session
