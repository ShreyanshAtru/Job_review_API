FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

WORKDIR /app

RUN apt-get update \
    && apt-get install --no-install-recommends -y libpq5 tesseract-ocr \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app app \
    && mkdir -p /app/media /app/private_uploads /app/staticfiles \
    && chown -R app:app /app/media /app/private_uploads /app/staticfiles

COPY requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app . .
USER app

# Pre-collect and compress static assets once at build time so cold starts don't redo it.
RUN DJANGO_DEBUG=false \
    DJANGO_SECRET_KEY=build-only-not-used-at-runtime \
    DJANGO_ALLOWED_HOSTS=localhost \
    python manage.py collectstatic --noinput

EXPOSE 8000
CMD ["uvicorn", "talent_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
