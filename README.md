# Talent Resume Coach

This repository is transitioning from a Django recruiter-review prototype to a **private resume coach for job seekers**. The target workflow is to upload a resume, provide a job description, review an evidence-backed fit report, and create a truthful job-specific resume version.

The Django app provides registration, login, password reset, and a private job-seeker dashboard with profile-picture and PDF/DOCX resume uploads. Resume files are stored outside the public media directory and can only be downloaded by their owner. Parsing, job comparison, and tailored exports are still to come. FastAPI provides health checks, Django SimpleJWT access-token validation, and strict Pydantic resume-profile schemas.

## Current stack

Python · Django · Django REST Framework · FastAPI · Pydantic v2 · SQLAlchemy async · PostgreSQL · Redis · Celery · SQLite for local Django-only development

## Repository layout

| Path | Purpose |
| --- | --- |
| `config/`, `manage.py` | Transitional Django UI and account service |
| `job_api/` | Existing recruiter-review app and tests |
| `src/talent_api/` | FastAPI routes, settings, JWT validation, resume schemas, and Celery app |
| `tests/` | API and schema tests with edge-case fixtures |
| `templates/`, `static/` | Current Django UI |
| `docker-compose.yml`, `Dockerfile` | Local Django, FastAPI, PostgreSQL, Redis, and Celery services |
| `docs/` | Product plan and architecture decision records |

## Start the local stack

Install Docker Desktop, copy the environment template, then start the services:

```bash
cp .env.example .env
docker compose up --build
```

The Django sign-in page is at `http://localhost:8000/accounts/login/`; registration is at `http://localhost:8000/accounts/register/`, and the personal dashboard is at `http://localhost:8000/`. The FastAPI service is at `http://localhost:8001/`; health endpoints are `/health/live` and `/health/ready`, and interactive API docs are at `/docs`.

Create the first Django administrator in another terminal:

```bash
docker compose exec web python manage.py createsuperuser
```

The dashboard sends resume uploads to FastAPI, which stores each file in the private shared volume and records its owner, SHA-256 hash, and status. A Celery worker extracts selectable or OCR text from PDFs and DOCX text, removes common contact details and account identifiers, builds an evidence-backed profile, and sends section chunks to Jina. The worker stores the profile version and its 1024-dimensional pgvector embeddings in Neon/Postgres. Authenticated endpoints include `GET /api/v1/resumes`, `POST /api/v1/resumes`, `GET /api/v1/resumes/{resume_id}/profile`, `GET /api/v1/resumes/{resume_id}/download`, `POST /api/v1/search`, and `POST /api/v1/match`. The Django service calls them using a short-lived SimpleJWT access token; API clients can obtain a token from `POST http://localhost:8000/api/token/` and send it as `Authorization: Bearer <access-token>`.

Compose is configured for local development. Do not use its fallback secrets or local file volumes for production.

To use Neon locally, copy `.env.example` to `.env`, set `DJANGO_DATABASE_URL` to the branch's direct Neon URL, set `DATABASE_URL` to the pooled Neon URL, and set `DATABASE_URL_UNPOOLED` to the direct URL for Alembic migrations. Add `JINA_API_KEY` from the Jina dashboard. Compose applies migrations on startup; the worker handles newly uploaded resumes. The configured embedding model is `jina-embeddings-v3` at 1024 dimensions.

## Run checks locally

```bash
python -m pip install -r requirements.txt
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
pytest
```

## CI

GitHub Actions runs on pushes and pull requests. It checks Django configuration and migration drift, then runs the Django suite and FastAPI/schema tests. The current tests cover account navigation, reviewer isolation in the legacy app, JWT validation, date normalization, overlapping roles, skill aliases, and evidence quote validation.

## Product plan

See [the product and implementation plan](docs/product-and-implementation-plan.md) and [the Django/FastAPI boundary decision](docs/architecture/adr-0001-django-fastapi-boundary.md). Legacy candidate records are preserved in the local SQLite database and are not automatically exposed to new resume-coach accounts.
