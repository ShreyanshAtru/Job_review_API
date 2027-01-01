"""Owner-scoped semantic resume search, Score v2 matching, guardrails, and MatchEvent logging."""

import hashlib
import logging
import time
from collections import defaultdict
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.eval_metrics import compute_score_v2
from talent_api.core.config import Settings
from talent_api.domain.jd_requirements import extract_known_skills, parse_jd_requirements
from talent_api.domain.normalization import is_parser_stale, union_profile_and_chunk_skills
from talent_api.persistence.models import MatchEvent, ResumeEmbedding, ResumeProfileVersion, ResumeRecord
from talent_api.schemas.retrieval import (
    MatchResponse,
    ResumeMatch,
    RetrievalRequest,
    ScoreBreakdown,
    SearchHit,
    SearchResponse,
)
from talent_api.services.jina_embeddings import JinaEmbeddingClient
from talent_api.services.resume_coach_service import ResumeCoachService, coach_prompt_version

logger = logging.getLogger(__name__)


class ResumeRetrievalService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def search(self, owner_user_id: int, request: RetrievalRequest) -> SearchResponse:
        started = time.perf_counter()
        vector = await JinaEmbeddingClient(self._settings).embed_query(request.query)
        distance = ResumeEmbedding.embedding.cosine_distance(vector)
        statement = (
            select(ResumeEmbedding, ResumeRecord.display_name, distance.label("distance"))
            .join(ResumeRecord, ResumeRecord.id == ResumeEmbedding.resume_id)
            .where(ResumeRecord.owner_user_id == owner_user_id)
            .order_by(distance)
            .limit(request.top_k)
        )
        if request.resume_id:
            statement = statement.where(ResumeRecord.id == request.resume_id)
        rows = (await self._session.execute(statement)).all()
        duration_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "Resume search ok | owner_user_id=%s resume_id=%s top_k=%d hits=%d duration_ms=%d",
            owner_user_id,
            request.resume_id or "all",
            request.top_k,
            len(rows),
            duration_ms,
        )
        return SearchResponse(
            results=[
                SearchHit(
                    resume_id=embedding.resume_id,
                    display_name=display_name,
                    section=embedding.section,
                    chunk_index=embedding.chunk_index,
                    content=embedding.content,
                    relevance=round(max(-1.0, min(1.0, 1.0 - float(distance_value))), 4),
                )
                for embedding, display_name, distance_value in rows
            ]
        )

    async def match(self, owner_user_id: int, job_description: str, resume_id: UUID | None, top_k: int) -> MatchResponse:
        started = time.perf_counter()
        search = await self.search(
            owner_user_id,
            RetrievalRequest(query=job_description, resume_id=resume_id, top_k=top_k),
        )
        grouped: dict[UUID, list[SearchHit]] = defaultdict(list)
        for hit in search.results:
            grouped[hit.resume_id].append(hit)
        if not grouped:
            logger.info(
                "JD match empty | owner_user_id=%s resume_id=%s duration_ms=%d",
                owner_user_id,
                resume_id or "all",
                int((time.perf_counter() - started) * 1000),
            )
            return MatchResponse(results=[])

        latest_versions = (
            select(
                ResumeProfileVersion.resume_id.label("resume_id"),
                func.max(ResumeProfileVersion.version).label("version"),
            )
            .join(ResumeRecord, ResumeRecord.id == ResumeProfileVersion.resume_id)
            .where(ResumeRecord.owner_user_id == owner_user_id, ResumeProfileVersion.resume_id.in_(grouped))
            .group_by(ResumeProfileVersion.resume_id)
            .subquery()
        )
        profiles = (
            await self._session.execute(
                select(
                    ResumeProfileVersion.resume_id,
                    ResumeProfileVersion.profile_json,
                    ResumeProfileVersion.parser_version,
                )
                .join(
                    latest_versions,
                    (ResumeProfileVersion.resume_id == latest_versions.c.resume_id)
                    & (ResumeProfileVersion.version == latest_versions.c.version),
                )
            )
        ).all()
        all_chunk_rows = (
            await self._session.execute(
                select(ResumeEmbedding.resume_id, ResumeEmbedding.content)
                .join(ResumeRecord, ResumeRecord.id == ResumeEmbedding.resume_id)
                .where(ResumeRecord.owner_user_id == owner_user_id, ResumeEmbedding.resume_id.in_(grouped))
            )
        ).all()
        chunk_texts_by_resume: dict[UUID, list[str]] = defaultdict(list)
        for chunk_resume_id, chunk_content in all_chunk_rows:
            if chunk_content:
                chunk_texts_by_resume[chunk_resume_id].append(chunk_content)

        profiles_by_resume: dict[UUID, dict] = {}
        parser_version_by_resume: dict[UUID, str] = {}
        skills_by_resume: dict[UUID, set[str]] = {}
        sources_by_resume: dict[UUID, dict[str, str]] = {}
        for profile_resume_id, profile_json, parser_version in profiles:
            profiles_by_resume[profile_resume_id] = profile_json or {}
            parser_version_by_resume[profile_resume_id] = str(parser_version or "")
            if is_parser_stale(parser_version):
                logger.warning(
                    "Stale resume profile detected | resume_id=%s parser_version=%s (run scripts/reparse_stale_resumes.py)",
                    profile_resume_id,
                    parser_version,
                )
            present_skills, skill_sources = union_profile_and_chunk_skills(
                profile_json,
                chunk_texts_by_resume.get(profile_resume_id, []),
                extract_known_skills,
            )
            skills_by_resume[profile_resume_id] = present_skills
            sources_by_resume[profile_resume_id] = skill_sources

        use_v2 = bool(self._settings.score_v2_enabled)
        score_version = "v2" if use_v2 else "v1"
        jd_reqs = parse_jd_requirements(job_description)
        jd_all_skills = (
            set(jd_reqs["mandatory"])
            | set(jd_reqs["preferred"])
            | {s for grp in jd_reqs["or_groups"] for s in grp}
        )
        raw_jd_skills = extract_known_skills(job_description)
        jd_parse_failed = len(jd_all_skills if use_v2 else raw_jd_skills) == 0 and len(job_description.strip()) > 500
        jd_hash = hashlib.sha256(job_description.encode("utf-8")).hexdigest()
        jd_length = len(job_description)
        prompt_ver = coach_prompt_version()

        coach = ResumeCoachService(self._settings) if resume_id is not None else None
        matches: list[ResumeMatch] = []
        for resume_key, hits in grouped.items():
            present = skills_by_resume.get(resume_key, set())
            chunk_texts = chunk_texts_by_resume.get(resume_key, [h.content for h in hits])
            guardrail_flags: set[str] = set()

            if use_v2:
                v2 = compute_score_v2(present, jd_reqs)
                matched = v2["matched_skills"]
                missing = v2["skills_to_review"]
                bd_dict = dict(v2["score_breakdown"])
                if jd_parse_failed:
                    bd_dict["score_v2"] = None
                    guardrail_flags.add("jd_parse_failed")
                breakdown: ScoreBreakdown | None = ScoreBreakdown.model_validate(bd_dict)
                computed_score: float | None = bd_dict["score_v2"]
                jd_skills_count = len(jd_all_skills)
                missing_mandatory_skills = list(bd_dict.get("missing_mandatory") or [])
                missing_preferred_count = len(bd_dict.get("missing_preferred") or [])
            else:
                matched = sorted(raw_jd_skills & present)
                missing = sorted(raw_jd_skills - present)
                total = len(matched) + len(missing)
                computed_score = round((len(matched) / total) * 100, 1) if total else None
                if jd_parse_failed:
                    computed_score = None
                    guardrail_flags.add("jd_parse_failed")
                breakdown = None
                jd_skills_count = len(raw_jd_skills)
                missing_mandatory_skills = list(missing)
                missing_preferred_count = 0

            parser_ver = parser_version_by_resume.get(resume_key)
            ai_review = None
            ai_review_status = "skipped"
            if coach is not None and resume_key == resume_id:
                ai_review, ai_review_status, coach_flags = await coach.review_with_guardrails(
                    profiles_by_resume.get(resume_key, {}),
                    hits,
                    job_description,
                    chunk_texts=chunk_texts,
                    present_skills=present,
                    jd_skills=jd_all_skills if use_v2 else raw_jd_skills,
                )
                guardrail_flags.update(coach_flags)

            max_rel = max(hit.relevance for hit in hits)
            avg_rel = round(sum(hit.relevance for hit in hits) / len(hits), 4)
            duration_ms = int((time.perf_counter() - started) * 1000)
            sorted_flags = sorted(guardrail_flags)

            event = MatchEvent(
                owner_user_id=owner_user_id,
                resume_id=resume_key,
                jd_hash=jd_hash,
                jd_length=jd_length,
                score=computed_score,
                score_version=score_version,
                parser_version=parser_ver,
                chunking_version="v1_section",
                prompt_version=prompt_ver,
                max_relevance=max_rel,
                avg_relevance=avg_rel,
                jd_skills_count=jd_skills_count,
                matched_count=len(matched),
                missing_mandatory_count=len(missing_mandatory_skills),
                missing_preferred_count=missing_preferred_count,
                missing_mandatory_skills=missing_mandatory_skills,
                jd_parse_failed=jd_parse_failed,
                guardrail_flags=sorted_flags,
                ai_review_status=ai_review_status,
                latency_ms=duration_ms,
            )
            self._session.add(event)
            await self._session.commit()
            await self._session.refresh(event)

            matches.append(
                ResumeMatch(
                    resume_id=resume_key,
                    display_name=hits[0].display_name,
                    relevance=max_rel,
                    evidence=hits,
                    matched_skills=matched,
                    skills_to_review=missing,
                    score_version=score_version,  # type: ignore[arg-type]
                    score_breakdown=breakdown,
                    skill_sources=sources_by_resume.get(resume_key, {}),
                    parser_version=parser_ver,
                    profile_is_stale=is_parser_stale(parser_ver),
                    match_event_id=event.id,
                    guardrail_flags=sorted_flags,
                    ai_review=ai_review,
                    ai_review_status=ai_review_status,
                )
            )
            logger.info(
                "JD match complete | owner_user_id=%s resume_id=%s event_id=%s version=%s score=%s flags=%s ai_review_status=%s duration_ms=%d",
                owner_user_id,
                resume_key,
                event.id,
                score_version,
                computed_score,
                sorted_flags or "none",
                ai_review_status,
                duration_ms,
            )
        matches.sort(key=lambda item: item.relevance, reverse=True)
        return MatchResponse(results=matches)


def _known_skills(text: str) -> set[str]:
    """Backward-compatible wrapper around jd_requirements.extract_known_skills."""
    return extract_known_skills(text)
