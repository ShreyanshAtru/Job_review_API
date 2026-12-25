"""Owner-scoped semantic resume search and transparent JD skill coverage."""

import re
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


class ResumeRetrievalService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def search(self, owner_user_id: int, request: RetrievalRequest) -> SearchResponse:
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
        search = await self.search(
            owner_user_id,
            RetrievalRequest(query=job_description, resume_id=resume_id, top_k=top_k),
        )
        grouped: dict[UUID, list[SearchHit]] = defaultdict(list)
        for hit in search.results:
            grouped[hit.resume_id].append(hit)
        if not grouped:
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
        skills_by_resume = {
            profile_resume_id: {
                canonical_skill(skill.get("raw_name", ""))
                for skill in profile_json.get("skills", [])
                if skill.get("raw_name")
            }
            for profile_resume_id, profile_json in profiles
        }
        required_skills = _known_skills(job_description)
        matches: list[ResumeMatch] = []
        for resume_key, hits in grouped.items():
            present = skills_by_resume.get(resume_key, set())
            matched = sorted(required_skills & present)
            missing = sorted(required_skills - present)
            matches.append(
                ResumeMatch(
                    resume_id=resume_key,
                    display_name=hits[0].display_name,
                    relevance=max(hit.relevance for hit in hits),
                    evidence=hits,
                    matched_skills=matched,
                    skills_to_review=missing,
                )
            )
        matches.sort(key=lambda item: item.relevance, reverse=True)
        return MatchResponse(results=matches)


def _known_skills(text: str) -> set[str]:
    found: set[str] = set()
    for alias, canonical in SKILL_ALIASES.items():
        phrase = "Amazon Web Services" if alias == "amazonwebservices" else alias
        pattern = rf"(?<![\w+#]){re.escape(phrase)}(?![\w+#])"
        if re.search(pattern, text, re.IGNORECASE):
            found.add(canonical)
    return found
