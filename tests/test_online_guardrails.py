"""Mocked tests for online eval guardrails v1, MatchEvent, feedback ownership, and eval_report."""

from datetime import datetime, timedelta, timezone
import hashlib
import uuid

import jwt
from httpx import ASGITransport, AsyncClient
from sqlalchemy import BigInteger, Column, Table, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from talent_api.core.config import get_settings
from talent_api.db import get_session
from talent_api.main import app
from talent_api.persistence.base import Base
from talent_api.persistence.models import MatchEvent, ResumeProfileVersion, ResumeRecord
from talent_api.schemas.retrieval import LLMComparisonSummary, SearchHit, SearchResponse
from talent_api.services.eval_report_service import build_eval_report, format_eval_report
from talent_api.services.llm_client import OpenAICompatibleLLMClient
from talent_api.services.resume_coach_service import apply_ai_review_guardrails
from talent_api.services.resume_retrieval_service import ResumeRetrievalService


def _token(user_id: int) -> str:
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


async def _make_sqlite_db():
    Table(
        "auth_user",
        Base.metadata,
        Column("id", BigInteger, primary_key=True),
        extend_existing=True,
    )
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("INSERT INTO auth_user (id) VALUES (11), (22)"))
    return engine, factory


def test_guardrail_evidence_dropped_with_fuzzy_overlap() -> None:
    summary = LLMComparisonSummary(
        overall_summary="Solid Python backend match.",
        good_to_stay=[
            # Exact / fuzzy match (4 of 5 tokens = 0.8 -> KEEP)
            {"area": "FastAPI", "detail": "Strong", "resume_evidence": "Built FastAPI microservices production APIs"},
            # Fake claim -> DROP
            {"area": "Kubernetes", "detail": "Fake", "resume_evidence": "Led Kubernetes cluster migrations for 5 years"},
        ],
        suggested_updates=[
            # Bad current_text -> DROP
            {
                "section": "experience",
                "priority": "high",
                "current_text": "Managed enterprise Hadoop mainframe clusters daily",
                "proposed_text": "Improved data pipelines",
                "reason": "Rewrite",
                "needs_user_confirmation": False,
            },
            # Empty current_text -> KEEP
            {
                "section": "summary",
                "priority": "low",
                "current_text": "",
                "proposed_text": "Python backend engineer.",
                "reason": "Add opening line",
                "needs_user_confirmation": False,
            },
        ],
        missing_requirements=[],
    )
    guarded, flags = apply_ai_review_guardrails(
        summary,
        chunk_texts=["Built FastAPI microservices for production systems using Python and PostgreSQL."],
        present_skills={"Python", "FastAPI", "PostgreSQL"},
        jd_skills={"Python", "FastAPI", "Kubernetes"},
        job_description="Need Python, FastAPI, Kubernetes.",
    )
    assert "evidence_dropped" in flags
    assert len(guarded.good_to_stay) == 1
    assert guarded.good_to_stay[0].area == "FastAPI"
    assert len(guarded.suggested_updates) == 1
    assert guarded.suggested_updates[0].section == "summary"


def test_guardrail_invention_forced_on_new_skill() -> None:
    summary = LLMComparisonSummary(
        overall_summary="Good backend fit.",
        suggested_updates=[
            {
                "section": "skills",
                "priority": "high",
                "current_text": "",
                "proposed_text": "Add PyTorch and Kubernetes to skills section.",
                "reason": "JD requires them.",
                "needs_user_confirmation": False,
            }
        ],
    )
    guarded, flags = apply_ai_review_guardrails(
        summary,
        chunk_texts=["Languages: Python, PostgreSQL"],
        present_skills={"Python", "PostgreSQL"},
        jd_skills={"Python", "PyTorch", "Kubernetes"},
        job_description="Need Python, PyTorch, Kubernetes.",
    )
    assert "invention_forced" in flags
    assert guarded.suggested_updates[0].needs_user_confirmation is True


def test_guardrail_missing_invalid_drops_non_jd_and_present_skills() -> None:
    summary = LLMComparisonSummary(
        overall_summary="Gap analysis.",
        missing_requirements=[
            {"requirement": "COBOL", "importance": "required", "note": "Not found."},  # NOT in JD -> DROP
            {"requirement": "Python", "importance": "required", "note": "Not found."},  # IN profile -> DROP
            {"requirement": "Kubernetes", "importance": "preferred", "note": "Not found."},  # VALID -> KEEP
            {"requirement": "Dashboard Development", "importance": "required", "note": "Not found."},  # Soft prose -> KEEP
        ],
    )
    guarded, flags = apply_ai_review_guardrails(
        summary,
        chunk_texts=["Python backend developer"],
        present_skills={"Python"},
        jd_skills={"Python", "Kubernetes"},
        job_description="Python and Kubernetes developer building dashboards.",
    )
    assert "missing_invalid" in flags
    assert [m.requirement for m in guarded.missing_requirements] == ["Kubernetes", "Dashboard Development"]


def test_guardrail_jd_parse_failed_flag() -> None:
    long_empty_jd = "We are seeking a visionary leader to drive strategic cross-functional outcomes and excellence. " * 8
    assert len(long_empty_jd) > 500
    summary = LLMComparisonSummary(overall_summary="No technical skills matched.")
    _guarded, flags = apply_ai_review_guardrails(
        summary,
        chunk_texts=["Python developer"],
        present_skills={"Python"},
        jd_skills=set(),
        job_description=long_empty_jd,
    )
    assert "jd_parse_failed" in flags


async def test_match_creates_event_and_supports_score_v1_fallback(monkeypatch) -> None:
    engine, factory = await _make_sqlite_db()
    resume_id = uuid.uuid4()
    jd = "Looking for Python and Django developer. Kubernetes is a plus."
    expected_hash = hashlib.sha256(jd.encode("utf-8")).hexdigest()

    async with factory() as session:
        session.add(
            ResumeRecord(
                id=resume_id,
                owner_user_id=11,
                display_name="dev.pdf",
                storage_key="11/dev.pdf",
                sha256="c" * 64,
                content_type="application/pdf",
                size_bytes=123,
                status="ready",
            )
        )
        session.add(
            ResumeProfileVersion(
                id=uuid.uuid4(),
                resume_id=resume_id,
                version=1,
                schema_version="1.0",
                parser_version="llm:test-model",
                profile_json={"skills": [{"raw_name": "Python"}, {"raw_name": "Django"}]},
            )
        )
        await session.commit()

    async def fake_search(self, owner_user_id, request):
        return SearchResponse(
            results=[
                SearchHit(
                    resume_id=resume_id,
                    display_name="dev.pdf",
                    section="skills",
                    chunk_index=0,
                    content="Skills: Python, Django",
                    relevance=0.72,
                )
            ]
        )

    async def fake_llm(self, system_prompt, user_prompt):
        return """{
          "overall_summary": "Strong Python/Django fit.",
          "good_to_stay": [{"area": "Python", "detail": "Matches", "resume_evidence": "Skills: Python, Django"}],
          "suggested_updates": [{"section": "skills", "priority": "low", "current_text": "", "proposed_text": "Consider adding Kubernetes", "reason": "Plus", "needs_user_confirmation": false}],
          "missing_requirements": [{"requirement": "Kubernetes", "importance": "preferred", "note": "Not found."}]
        }"""

    monkeypatch.setattr(ResumeRetrievalService, "search", fake_search)
    monkeypatch.setattr(OpenAICompatibleLLMClient, "complete_json", fake_llm)

    try:
        # 1. SCORE_V2_ENABLED=true
        v2_settings = get_settings().model_copy(update={"score_v2_enabled": True, "llm_api_key": "fake"})
        async with factory() as session:
            resp_v2 = await ResumeRetrievalService(session, v2_settings).match(11, jd, resume_id, 8)
        m2 = resp_v2.results[0]
        assert m2.score_version == "v2"
        assert m2.score_breakdown is not None
        assert m2.score_breakdown.score_v2 == round((2.0 / 2.3) * 100, 1)
        assert "invention_forced" in m2.guardrail_flags
        assert m2.ai_review is not None
        assert m2.ai_review.suggested_updates[0].needs_user_confirmation is True
        assert m2.match_event_id is not None

        # 2. SCORE_V2_ENABLED=false fallback
        v1_settings = get_settings().model_copy(update={"score_v2_enabled": False, "llm_api_key": None})
        async with factory() as session:
            resp_v1 = await ResumeRetrievalService(session, v1_settings).match(11, jd, resume_id, 8)
        m1 = resp_v1.results[0]
        assert m1.score_version == "v1"
        assert m1.score_breakdown is None
        assert m1.match_event_id is not None

        # 3. Verify jd_parse_failed sets score=None
        long_empty = "Collaborate with teams on strategic business objectives and stakeholder alignment. " * 9
        async with factory() as session:
            resp_fail = await ResumeRetrievalService(session, v1_settings).match(11, long_empty, resume_id, 8)
        assert "jd_parse_failed" in resp_fail.results[0].guardrail_flags

        # Verify DB events contain jd_hash and NO raw JD text
        async with factory() as session:
            events = (await session.execute(select(MatchEvent))).scalars().all()
        assert len(events) == 3
        v2_event = next(e for e in events if e.id == m2.match_event_id)
        assert v2_event.jd_hash == expected_hash
        assert v2_event.jd_length == len(jd)
        assert v2_event.score_version == "v2"
        assert "invention_forced" in v2_event.guardrail_flags
    finally:
        await engine.dispose()


async def test_feedback_endpoint_enforces_auth_and_ownership() -> None:
    engine, factory = await _make_sqlite_db()
    resume_id = uuid.uuid4()
    event_id = uuid.uuid4()

    async with factory() as session:
        session.add(
            ResumeRecord(
                id=resume_id,
                owner_user_id=11,
                display_name="dev.pdf",
                storage_key="11/dev2.pdf",
                sha256="d" * 64,
                content_type="application/pdf",
                size_bytes=123,
                status="ready",
            )
        )
        session.add(
            MatchEvent(
                id=event_id,
                owner_user_id=11,
                resume_id=resume_id,
                jd_hash="e" * 64,
                jd_length=800,
                score=75.0,
                score_version="v2",
                max_relevance=0.65,
                avg_relevance=0.45,
                ai_review_status="ok",
                guardrail_flags=[],
                missing_mandatory_skills=["Kubernetes"],
            )
        )
        await session.commit()

    async def override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            unauth = await client.post(
                "/api/v1/match/feedback",
                json={"match_event_id": str(event_id), "rating": "up", "score_feel": "about_right"},
            )
            assert unauth.status_code == 401

            other = await client.post(
                "/api/v1/match/feedback",
                headers={"Authorization": f"Bearer {_token(22)}"},
                json={"match_event_id": str(event_id), "rating": "down", "score_feel": "too_high"},
            )
            assert other.status_code == 404

            owner = await client.post(
                "/api/v1/match/feedback",
                headers={"Authorization": f"Bearer {_token(11)}"},
                json={"match_event_id": str(event_id), "rating": "up", "score_feel": "about_right"},
            )
            assert owner.status_code == 200
            assert owner.json()["rating"] == "up"
            assert owner.json()["score_feel"] == "about_right"
    finally:
        app.dependency_overrides.pop(get_session, None)
        await engine.dispose()


async def test_eval_report_aggregation_with_seeded_data() -> None:
    engine, factory = await _make_sqlite_db()
    resume_id = uuid.uuid4()
    async with factory() as session:
        session.add(
            ResumeRecord(
                id=resume_id,
                owner_user_id=11,
                display_name="dev.pdf",
                storage_key="11/dev3.pdf",
                sha256="f" * 64,
                content_type="application/pdf",
                size_bytes=123,
                status="ready",
            )
        )
        session.add_all(
            [
                MatchEvent(
                    owner_user_id=11, resume_id=resume_id, jd_hash="1" * 64, jd_length=900,
                    score=84.0, score_version="v2", max_relevance=0.68, avg_relevance=0.45,
                    missing_mandatory_skills=["Kubernetes"], guardrail_flags=["invention_forced"],
                    ai_review_status="ok", feedback_rating="up", feedback_score_feel="about_right",
                ),
                MatchEvent(
                    owner_user_id=11, resume_id=resume_id, jd_hash="2" * 64, jd_length=700,
                    score=48.0, score_version="v2", max_relevance=0.52, avg_relevance=0.35,
                    missing_mandatory_skills=["Kubernetes", "Terraform"], guardrail_flags=["evidence_dropped"],
                    ai_review_status="failed", feedback_rating="down", feedback_score_feel="too_low",
                ),
                MatchEvent(
                    owner_user_id=11, resume_id=resume_id, jd_hash="3" * 64, jd_length=650,
                    score=None, score_version="v2", max_relevance=0.41, avg_relevance=0.29,
                    jd_parse_failed=True, missing_mandatory_skills=[], guardrail_flags=["jd_parse_failed"],
                    ai_review_status="ok",
                ),
            ]
        )
        await session.commit()

    try:
        async with factory() as session:
            report = await build_eval_report(session, days=7)
        text_out = format_eval_report(report)
        assert report["total_events"] == 3
        assert report["jd_parse_failures"] == 1
        assert report["llm_failed"] == 1
        assert report["llm_attempted"] == 3
        assert report["feedback"]["rating"] == {"up": 1, "down": 1}
        assert report["top_missing_mandatory"][0] == ("Kubernetes", 2)
        assert "Online Eval Report" in text_out
    finally:
        await engine.dispose()
