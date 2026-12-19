# ADR 0001: Keep Django as the account/UI shell and add a FastAPI resume API

- **Status:** Accepted for the first implementation milestone
- **Date:** 2026-12-18

## Context

The existing application has a Django account flow, templates, and legacy recruiter-oriented candidate records. The product direction is now a private resume coach for job seekers. Replacing the UI and account system at the same time as adding parsing would combine unrelated migrations and risk exposing existing candidate data.

## Decision

- Keep Django as the transitional account and UI service.
- Build new resume-domain APIs under FastAPI `/api/v1`.
- Django SimpleJWT issues access tokens. FastAPI validates signed access tokens using the shared `DJANGO_SECRET_KEY` environment variable and requires the `user_id` and `token_type=access` claims.
- FastAPI uses the authenticated Django user ID as the owner key for every user-owned resume resource. It must never accept an owner ID from an untrusted request body as the authorization source.
- PostgreSQL is the target durable database for both services in Compose. Django continues to use the existing local SQLite database when `DJANGO_DATABASE_URL` is unset.
- Legacy `Candidate` rows remain unchanged and are not imported into user-owned resume records. Any future import must explicitly map ownership and preserve a backup.
- Celery and Redis provide the worker boundary for long-running parsing and OCR tasks. HTTP requests only create/query durable job state.

## Security and operations

- Development may use the documented local fallback secret; production must set a strong secret through the environment.
- Access tokens only are accepted by FastAPI. Refresh tokens are rejected.
- Because HMAC signing uses one shared secret, only trusted services may receive it. Before external production deployment, move to a key rotation process or an identity provider with asymmetric token signing.
- Local Compose settings are for development; production must use managed secrets, HTTPS, durable object storage, and separately managed database/Redis credentials.

## Consequences

- FastAPI exposes protected `/api/v1/me`, `GET /api/v1/resumes`, `POST /api/v1/resumes`, and owner-filtered resume downloads; Django dashboard actions call these endpoints with a short-lived SimpleJWT access token.
- Django and FastAPI share the private resume volume in Compose. FastAPI also reads legacy Django resume rows so existing uploads remain visible during the transition.
- Django and FastAPI can be developed and deployed separately while sharing identity and PostgreSQL infrastructure.
- The shared token secret and Django user-ID claim create a temporary coupling that must be revisited before the services become independently operated.
