# Product Direction and Implementation Plan

## Product decision

Build a **private, candidate-facing resume coach**. A user keeps one or more source resumes, supplies a job description by pasting text or importing a URL, reviews an evidence-backed fit report, and creates a job-specific resume draft they can edit and export.

The system helps users explain their real experience clearly. It must not invent qualifications, change source facts automatically, or promise to beat AI detectors. Suggestions and generated drafts remain reviewable by the user.

## Core user journey

1. A person registers and has a private account.
2. They upload a PDF or DOCX resume.
3. The service parses the document into a structured profile and shows extracted facts with source page and evidence text.
4. They open a dedicated job-tailoring workspace and provide a job description by pasting text or entering a URL. URL extraction is limited to the submitted page, and the extracted text is reviewable before analysis.
5. They review an evidence-backed comparison of the job requirements and their resume.
6. They accept, edit, or skip grounded suggestions, preview a separate job-specific resume, and download it in a supported document format.

## Architecture decisions

- Treat the signed-in person as the resume owner. Every resume, job analysis, fit report, file, and tailored version is scoped to that user.
- Keep the current Django UI and account flow as a transitional shell. Build new parsing and matching APIs in FastAPI. Avoid adding more recruiter-review features to the existing Django candidate dashboard.
- Use PostgreSQL as the durable source of truth, Redis as Celery broker/cache, and object storage for original resume files. A database row records each processing job and its state.
- Use Celery for document parsing, OCR, VLM, and embedding jobs. Keep upload and status endpoints fast and return a job ID.
- Start with text extraction, structured schemas, and evidence validation. Add Qdrant only after the baseline matching tests show that vector retrieval helps; do not make a vector database a prerequisite for the first usable version.
- The existing Candidate/assigned-reviewer model is recruiter-oriented. Replace it with user-owned resume records through an explicit data migration. Do not silently expose or reassign existing candidate records.
- Keep raw resume/PII access separate from redacted text used for model prompts, embeddings, and traces. Require users to review any generated edits before saving them as a tailored version.
- Make job tailoring a dedicated, polished AI workspace, separate from the existing profile and resume-library dashboard. See [Job Tailoring Workspace Product Plan](job-tailoring-workspace-plan.md) for the feature breakdown and acceptance criteria.

## Target data model

- `User`: account identity and authentication.
- `Resume`: owner, original file location, SHA-256, file type, upload time, and processing status.
- `ResumeProfileVersion`: validated structured JSON, parser/model version, and creation time.
- `EvidenceSpan`: profile field, page number, and source quote used to support an extracted fact.
- `JobTarget`: owner, pasted text or source URL, fetched text snapshot, normalized requirements, and review status.
- `FitAnalysis`: resume version, job target, matched requirements, gaps, evidence, and analysis version.
- `TailoredResumeVersion`: job-specific structured draft, parent profile version, approved edits, and export metadata.

Use a per-user ownership foreign key on every user-owned table. Add an organization/workspace layer only when shared team accounts become a product requirement.

## Implementation status

- Phase 0 data inventory found 2 Django users, 1 legacy candidate, and 1 unassigned legacy candidate. The SQLite database was backed up outside the repository to `/private/tmp/Job_review_API_pre_resume_coach_20261218.sqlite3`; legacy rows remain unchanged.
- Phase 1 now includes Django SimpleJWT validation, owner-scoped resume listing, SQLAlchemy persistence models and Alembic migrations, PostgreSQL/Redis/Celery Compose services, health endpoints, and an automated two-user isolation test.
- Phase 2 includes strict Pydantic profile/date/evidence schemas and domain normalization with schema tests.
- Compose was built and started locally. PostgreSQL, Redis, FastAPI readiness, FastAPI docs, and the Django login page responded successfully. Containers were stopped afterward; named database/cache volumes were retained.
- The dashboard proxies resume uploads, listings, and downloads through authenticated FastAPI endpoints. New records use the FastAPI persistence model and a shared private file volume; FastAPI also reads legacy Django resume rows so existing Compose uploads remain visible. Parsing and job matching are still pending.

## Small-step implementation plan

### Phase 0 — Lock the scope and protect current data

- [x] Write down the candidate-facing product boundaries: personal resume workspace, job comparison, truthful edits, and exports.
- [x] Inventory the current SQLite records and uploaded files; create a backup before schema changes.
- [x] Decide how any existing recruiter candidate records should be archived or explicitly mapped. Do not assign them to newly registered users automatically.
- [x] Add an architecture decision record for the Django UI/FastAPI API boundary and the authentication token each service will accept.

**Done when:** there is one agreed data owner for each resume and no existing record is silently shared across accounts.

### Phase 1 — Lay down the target structure and local services

- [x] Add a `src/talent_api/` FastAPI app with versioned `/api/v1` routers, configuration, and health endpoints.
- [x] Add Pydantic v2 request/response schemas and a domain/service layer separate from HTTP routes.
- [x] Add Docker Compose for the API, PostgreSQL, Redis, and Celery worker. Keep Qdrant optional until the retrieval phase.
- [x] Move secrets and environment-specific settings out of source code; define development and production settings separately.
- [x] Add API authentication and prove that a user cannot read another user’s records.

**Done when:** the API, database, and worker start locally; migrations run; health checks work; ownership checks have automated tests.

### Phase 2 — Define strict resume schemas and normalization

- [x] Define schemas for contact fields, skills, education, roles, projects, dates, and evidence.
- [x] Normalize dates to month precision and represent current roles explicitly.
- [x] Calculate total experience by merging overlapping date intervals in code.
- [x] Add a small skill alias map, such as `ReactJS` and `React.js` to `React`.
- [x] Require source page and quote evidence for extracted employment and education facts.
- [x] Validate quotes against normalized extracted text; reject or flag unsupported fields.
- [x] Add fixtures for missing dates, overlapping roles, multi-column text, and absent contact details.

**Done when:** schema tests prove types, normalization, overlap handling, and evidence quote behavior without calling an LLM.

### Phase 3 — Build secure upload and document ingestion

- [x] Add `POST /api/v1/resumes` with file size limits, PDF/DOCX validation, and generated private storage names.
- [x] Calculate SHA-256 at upload and create a durable resume row with a per-user duplicate constraint.
- [x] Add an owner-filtered list and download path for new uploads; preserve visibility of legacy Django uploads.
- [ ] Return `202 Accepted` and a job ID; add a status endpoint for queued, processing, complete, and failed states.
- [ ] Extract PDF text with PyMuPDF and DOCX text with `python-docx` in a Celery worker.
- [ ] Detect pages with insufficient text and route only those pages to OCR/VLM fallback.
- [ ] Record page-aware extracted text and route reason for later review.
- [ ] Add retries, timeouts, cleanup of temporary files, and safe error messages.

**Done when:** text PDFs and DOCX files parse asynchronously, duplicate uploads are idempotent, and scanned/complex fixtures select the fallback path.

### Phase 4 — Add privacy and user-reviewed profile editing

- [ ] Separate raw identity data and original files from redacted profile text.
- [ ] Add PII detection/redaction before model calls, indexing, and observability traces.
- [ ] Build a profile review screen that shows each extracted field beside its evidence.
- [ ] Let users correct extraction errors and save a new version without overwriting the original file or prior profile version.
- [ ] Add account export and deletion paths before accepting real user resumes.

**Done when:** model/index inputs contain no direct contact details, profile edits are versioned, and users can inspect and remove their data.

### Phase 5 — Add job description intake

- [ ] Add `POST /api/v1/jobs` for pasted job text first.
- [ ] Normalize role title, required/preferred skills, experience, education, and location into a strict schema.
- [ ] Show the extracted requirements to the user for correction before matching.
- [ ] Add URL import only after safe outbound-fetch controls are implemented: allow only HTTP(S), block private/internal IP ranges, re-check redirects and DNS resolutions, and cap response size/time.
- [ ] Preserve the source URL and extracted text so users can see what was analyzed.

**Done when:** a user can submit pasted text, review/edit normalized requirements, and a URL importer cannot reach local or private network services.

### Phase 6 — Match resumes to jobs with evidence

- [ ] Start with deterministic skill, role, and experience comparisons and return evidence for every match.
- [ ] Distinguish `not found in resume` from `does not meet requirement`.
- [ ] Exclude name, email, phone, age, gender, and other irrelevant protected traits from ranking inputs.
- [ ] Build a small human-labeled resume/job set and measure precision/recall before choosing a score threshold.
- [ ] Add section-based chunks and dense+sparse retrieval only when baseline tests show better recall.
- [ ] Rerank a bounded top-K set and return explainable evidence and gaps, not an opaque pass/fail verdict.

**Done when:** every fit report is reproducible for a stored version, shows supporting evidence, and passes evaluation thresholds chosen from labeled examples.

### Phase 7 — Generate and export tailored resume versions

- [ ] Generate suggestions only from facts supported by the source profile and evidence.
- [ ] Show a field-by-field diff and require user approval before saving.
- [ ] Save each tailored resume against a specific job and source profile version.
- [ ] Export validated JSON first.
- [ ] Add a reviewed LaTeX template and safe PDF generation after JSON exports are stable.
- [ ] Test that exports do not contain new unsupported skills, dates, employers, or qualifications.

**Done when:** a user can edit and export a job-specific resume while retaining the original profile and a clear edit history.

### Phase 8 — Production readiness and evaluation

- [ ] Pin dependencies and add reproducible development/CI builds.
- [ ] Add integration CI for PostgreSQL and Redis; keep model providers mocked in regular pull-request tests.
- [ ] Add a separate evaluation command for extraction accuracy, quote validity, routing decisions, ranking quality, latency, and token cost.
- [ ] Add tracing with prompts and outputs redacted; never send raw resumes or PII to traces.
- [ ] Add rate limits, upload quotas, retention rules, encrypted backups, and dependency/security scanning.
- [ ] Configure production email, allowed hosts, HTTPS, logging, and operational alerts.

**Done when:** production configuration is environment-driven, PII-free telemetry is verified, and restore/deletion procedures are documented.

## First implementation milestone

Start with **Phase 0, Phase 1, and Phase 2**. This creates the correct ownership model and validated profile contract before adding parsers or model calls. The first user-visible milestone should then be a private resume upload, parse-status page, and evidence-backed profile review—not semantic search yet.
