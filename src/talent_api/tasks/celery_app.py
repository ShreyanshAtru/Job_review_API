from celery import Celery

from talent_api.core.config import get_settings

settings = get_settings()
celery_app = Celery(
    "talent_api",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["talent_api.tasks.health", "talent_api.tasks.resume_processing"],
)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_default_queue="resume-processing",
)
celery_app.autodiscover_tasks(["talent_api.tasks"])
