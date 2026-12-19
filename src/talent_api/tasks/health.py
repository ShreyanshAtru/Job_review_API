from talent_api.tasks.celery_app import celery_app


@celery_app.task(name="talent_api.tasks.health.ping")
def ping() -> str:
    return "pong"
