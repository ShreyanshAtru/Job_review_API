from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from talent_api.schemas.resume import ResumeProfile

QueryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=24000)]


class RetrievalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query: QueryText
    resume_id: UUID | None = None
    top_k: int = Field(default=8, ge=1, le=30)


class MatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    job_description: QueryText
    resume_id: UUID | None = None
    top_k: int = Field(default=8, ge=1, le=30)


class SearchHit(BaseModel):
    resume_id: UUID
    display_name: str
    section: str
    chunk_index: int
    content: str
    relevance: float


class SearchResponse(BaseModel):
    results: list[SearchHit]


class ResumeMatch(BaseModel):
    resume_id: UUID
    display_name: str
    relevance: float
    evidence: list[SearchHit]
    matched_skills: list[str]
    skills_to_review: list[str]


class MatchResponse(BaseModel):
    results: list[ResumeMatch]


class ResumeProfileResponse(BaseModel):
    resume_id: UUID
    version: int
    schema_version: str
    parser_version: str
    profile: ResumeProfile
