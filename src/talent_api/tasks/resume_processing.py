"""Celery entry point for CPU/network-bound resume processing."""

import asyncio
import uuid

from talent_api.core.config import get_settings
from talent_api.db import AsyncSessionLocal, engine
from talent_api.services.resume_processing_service import ResumeProcessingService
from talent_api.tasks.celery_app import celery_app


async def _process_resume(resume_id: str) -> None:
    try:
        async with AsyncSessionLocal() as session:
            await ResumeProcessingService(session, get_settings()).process(uuid.UUID(resume_id))
    finally:
        await engine.dispose()


@celery_app.task(name="talent_api.tasks.resume_processing.process_resume")
def process_resume(resume_id: str) -> None:
    asyncio.run(_process_resume(resume_id))
