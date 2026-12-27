"""Owner-scoped semantic resume search and transparent JD skill coverage."""

import logging
import re
import time
from collections import defaultdict
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from talent_api.core.config import Settings
from talent_api.domain.normalization import canonical_skill
from talent_api.domain.taxonomy import SKILL_ALIASES
from talent_api.persistence.models import ResumeEmbedding, ResumeProfileVersion, ResumeRecord
from talent_api.schemas.retrieval import MatchResponse, ResumeMatch, RetrievalRequest, SearchHit, SearchResponse
from talent_api.services.jina_embeddings import JinaEmbeddingClient
from talent_api.services.resume_coach_service import ResumeCoachService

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
                select(ResumeProfileVersion.resume_id, ResumeProfileVersion.profile_json)
                .join(
                    latest_versions,
                    (ResumeProfileVersion.resume_id == latest_versions.c.resume_id)
                    & (ResumeProfileVersion.version == latest_versions.c.version),
                )
            )
        ).all()
        profiles_by_resume = {
            profile_resume_id: profile_json
            for profile_resume_id, profile_json in profiles
        }
        skills_by_resume = {
            profile_resume_id: {
                canonical_skill(skill.get("raw_name", ""))
                for skill in profile_json.get("skills", [])
                if skill.get("raw_name")
            }
            for profile_resume_id, profile_json in profiles
        }
        required_skills = _known_skills(job_description)
        coach = ResumeCoachService(self._settings) if resume_id is not None else None
        matches: list[ResumeMatch] = []
        for resume_key, hits in grouped.items():
            present = skills_by_resume.get(resume_key, set())
            matched = sorted(required_skills & present)
            missing = sorted(required_skills - present)
            ai_review = None
            ai_review_status = "skipped"
            if coach is not None and resume_key == resume_id:
                ai_review, ai_review_status = await coach.review(
                    profiles_by_resume.get(resume_key, {}),
                    hits,
                    job_description,
                )
            matches.append(
                ResumeMatch(
                    resume_id=resume_key,
                    display_name=hits[0].display_name,
                    relevance=max(hit.relevance for hit in hits),
                    evidence=hits,
                    matched_skills=matched,
                    skills_to_review=missing,
                    ai_review=ai_review,
                    ai_review_status=ai_review_status,
                )
            )
            logger.info(
                "JD match complete | owner_user_id=%s resume_id=%s hits=%d matched_skills=%d missing_skills=%d ai_review_status=%s duration_ms=%d",
                owner_user_id,
                resume_key,
                len(hits),
                len(matched),
                len(missing),
                ai_review_status,
                int((time.perf_counter() - started) * 1000),
            )
        matches.sort(key=lambda item: item.relevance, reverse=True)
        return MatchResponse(results=matches)


def _known_skills(text: str) -> set[str]:
    found: set[str] = set()
    for alias, canonical in SKILL_ALIASES.items():
        if canonical in found:
            continue
        pattern = rf"(?<![\w+#]){re.escape(alias)}(?![\w+#]|\.[A-Za-z0-9])"
        if re.search(pattern, text, re.IGNORECASE):
            found.add(canonical)
    return found
