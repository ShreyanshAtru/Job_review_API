from datetime import datetime, timedelta, timezone
import uuid

import jwt
from httpx import ASGITransport, AsyncClient
from sqlalchemy import BigInteger, Column, Table, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from talent_api.core.config import get_settings
from talent_api.db import get_session
from talent_api.main import app
from talent_api.persistence.base import Base
from talent_api.persistence.models import LegacyDjangoResume, ResumeRecord
from talent_api.schemas.retrieval import MatchResponse, SearchResponse
from talent_api.services.resume_retrieval_service import ResumeRetrievalService
from talent_api.tasks.resume_processing import process_resume


def _access_token(user_id: int = 42) -> str:
    settings = get_settings()
    return jwt.encode(
        {
            "user_id": user_id,
            "token_type": "access",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        },
        settings.jwt_signing_key,
        algorithm=settings.jwt_algorithm,
    )


async def test_liveness_endpoint_is_public() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_account_endpoint_requires_authentication() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/me")
    assert response.status_code == 401


async def test_account_endpoint_reads_django_access_token() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {_access_token(91)}"},
        )
    assert response.status_code == 200
    assert response.json() == {"user_id": 91}


async def test_account_endpoint_rejects_refresh_token() -> None:
    token = jwt.encode(
        {
            "user_id": 91,
            "token_type": "refresh",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        },
        get_settings().jwt_signing_key,
        algorithm=get_settings().jwt_algorithm,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


async def test_resume_list_is_scoped_to_the_token_owner() -> None:
    Table(
        "auth_user",
        Base.metadata,
        Column("id", BigInteger, primary_key=True),
        extend_existing=True,
    )
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    async with session_factory() as session:
        session.add_all(
            [
                ResumeRecord(
                    id=uuid.uuid4(),
                    owner_user_id=11,
                    display_name="Resume.pdf",
                    storage_key="11/one.pdf",
                    sha256="a" * 64,
                    content_type="application/pdf",
                    size_bytes=100,
                    status="ready",
                ),
                ResumeRecord(
                    id=uuid.uuid4(),
                    owner_user_id=22,
                    display_name="Resume.docx",
                    storage_key="22/two.docx",
                    sha256="b" * 64,
                    content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    size_bytes=200,
                    status="ready",
                ),
            ]
        )
        await session.commit()

    async def override_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await client.get(
                "/api/v1/resumes",
                headers={"Authorization": f"Bearer {_access_token(11)}"},
            )
            second = await client.get(
                "/api/v1/resumes",
                headers={"Authorization": f"Bearer {_access_token(22)}"},
            )
        assert first.status_code == 200
        assert [item["display_name"] for item in first.json()] == ["Resume.pdf"]
        assert second.status_code == 200
        assert [item["display_name"] for item in second.json()] == ["Resume.docx"]
    finally:
        app.dependency_overrides.pop(get_session, None)
        await engine.dispose()


async def test_uploaded_and_legacy_resumes_are_listed_and_downloaded_by_owner(
    tmp_path, monkeypatch
) -> None:
    Table(
        "auth_user",
        Base.metadata,
        Column("id", BigInteger, primary_key=True),
        extend_existing=True,
    )
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(text("INSERT INTO auth_user (id) VALUES (11), (22)"))

    legacy_file = tmp_path / "resumes" / "11" / "old-resume.pdf"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_bytes(b"%PDF-1.4 legacy resume")
    async with session_factory() as session:
        session.add(
            LegacyDjangoResume(
                id=7,
                user_id=11,
                file="resumes/11/old-resume.pdf",
                original_filename="old-resume.pdf",
                uploaded_at=datetime(2026, 12, 18, tzinfo=timezone.utc),
            )
        )
        await session.commit()

    async def override_session():
        async with session_factory() as session:
            yield session

    test_settings = get_settings().model_copy(update={"resume_storage_dir": tmp_path})
    monkeypatch.setattr(process_resume, "delay", lambda _resume_id: None)
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: test_settings
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            upload = await client.post(
                "/api/v1/resumes",
                headers={"Authorization": f"Bearer {_access_token(11)}"},
                files={"file": ("new-resume.pdf", b"%PDF-1.4 new resume", "application/pdf")},
            )
            assert upload.status_code == 201
            new_resume_id = upload.json()["id"]

            listing = await client.get(
                "/api/v1/resumes",
                headers={"Authorization": f"Bearer {_access_token(11)}"},
            )
            assert listing.status_code == 200
            assert {item["display_name"] for item in listing.json()} == {
                "old-resume.pdf",
                "new-resume.pdf",
            }

            legacy_download = await client.get(
                "/api/v1/resumes/legacy-7/download",
                headers={"Authorization": f"Bearer {_access_token(11)}"},
            )
            assert legacy_download.status_code == 200
            assert b"legacy resume" in legacy_download.content

            denied = await client.get(
                f"/api/v1/resumes/{new_resume_id}/download",
                headers={"Authorization": f"Bearer {_access_token(22)}"},
            )
            assert denied.status_code == 404
    finally:
        app.dependency_overrides.pop(get_session, None)
        app.dependency_overrides.pop(get_settings, None)
        await engine.dispose()


async def test_match_and_search_accept_uuid_string_in_json(monkeypatch) -> None:
    resume_id = uuid.uuid4()
    captured: list[tuple[str, uuid.UUID | None]] = []

    async def fake_match(self, owner_user_id, job_description, parsed_resume_id, top_k):
        captured.append(("match", parsed_resume_id))
        return MatchResponse(results=[])

    async def fake_search(self, owner_user_id, request):
        captured.append(("search", request.resume_id))
        return SearchResponse(results=[])

    async def override_session():
        yield None

    monkeypatch.setattr(ResumeRetrievalService, "match", fake_match)
    monkeypatch.setattr(ResumeRetrievalService, "search", fake_search)
    app.dependency_overrides[get_session] = override_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            match_response = await client.post(
                "/api/v1/match",
                headers={"Authorization": f"Bearer {_access_token(11)}"},
                json={
                    "resume_id": str(resume_id),
                    "job_description": "Python backend engineer with PostgreSQL experience.",
                    "top_k": 8,
                },
            )
            search_response = await client.post(
                "/api/v1/search",
                headers={"Authorization": f"Bearer {_access_token(11)}"},
                json={
                    "resume_id": str(resume_id),
                    "query": "Python backend engineer",
                    "top_k": 8,
                },
            )
            invalid_response = await client.post(
                "/api/v1/match",
                headers={"Authorization": f"Bearer {_access_token(11)}"},
                json={
                    "resume_id": "not-a-uuid",
                    "job_description": "Python backend engineer with PostgreSQL experience.",
                    "top_k": 8,
                },
            )
        assert match_response.status_code == 200
        assert search_response.status_code == 200
        assert invalid_response.status_code == 422
        assert captured == [("match", resume_id), ("search", resume_id)]
    finally:
        app.dependency_overrides.pop(get_session, None)
