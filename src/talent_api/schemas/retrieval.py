from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from talent_api.schemas.resume import ContactInfo, ResumeProfile

QueryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=24000)]


class RetrievalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query: QueryText
    resume_id: UUID | None = Field(default=None, strict=False)
    top_k: int = Field(default=8, ge=1, le=30)


class MatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    job_description: QueryText
    resume_id: UUID | None = Field(default=None, strict=False)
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


class StayItem(BaseModel):
    area: str = Field(max_length=120)
    detail: str = Field(max_length=400)
    resume_evidence: str = Field(default="", max_length=400)


class UpdateSuggestion(BaseModel):
    section: Literal["summary", "skills", "experience", "projects", "education"] = "experience"
    priority: Literal["high", "medium", "low"] = "medium"
    current_text: str = Field(default="", max_length=1200)
    proposed_text: str = Field(max_length=1200)
    reason: str = Field(max_length=400)
    needs_user_confirmation: bool = False


class MissingRequirement(BaseModel):
    requirement: str = Field(max_length=200)
    importance: Literal["required", "preferred", "uncertain"] = "uncertain"
    note: str = Field(max_length=320)


class LLMComparisonSummary(BaseModel):
    model: str = Field(default="", max_length=120)
    overall_summary: str = Field(max_length=500)
    good_to_stay: list[StayItem] = Field(default_factory=list, max_length=8)
    suggested_updates: list[UpdateSuggestion] = Field(default_factory=list, max_length=8)
    missing_requirements: list[MissingRequirement] = Field(default_factory=list, max_length=12)


class ScoreBreakdown(BaseModel):
    score_v2: float | None = None
    mandatory_matched: int = 0
    mandatory_total: int = 0
    preferred_matched: int = 0
    preferred_total: int = 0
    or_matched: int = 0
    or_total: int = 0
    missing_mandatory: list[str] = Field(default_factory=list)
    missing_preferred: list[str] = Field(default_factory=list)


class MatchFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    match_event_id: UUID = Field(strict=False)
    rating: Literal["up", "down"]
    score_feel: Literal["too_high", "about_right", "too_low"]


class MatchFeedbackResponse(BaseModel):
    match_event_id: UUID
    rating: Literal["up", "down"]
    score_feel: Literal["too_high", "about_right", "too_low"]
    feedback_at: str


class ResumeMatch(BaseModel):
    resume_id: UUID
    display_name: str
    relevance: float
    evidence: list[SearchHit]
    matched_skills: list[str]
    skills_to_review: list[str]
    score_version: Literal["v1", "v2"] = "v2"
    score_breakdown: ScoreBreakdown | None = None
    skill_sources: dict[str, str] = Field(default_factory=dict)
    parser_version: str | None = None
    profile_is_stale: bool = False
    match_event_id: UUID | None = None
    guardrail_flags: list[str] = Field(default_factory=list)
    ai_review: LLMComparisonSummary | None = None
    ai_review_status: Literal["ok", "unconfigured", "skipped", "failed"] = "skipped"


class MatchResponse(BaseModel):
    results: list[ResumeMatch]


class ResumeProfileResponse(BaseModel):
    resume_id: UUID
    version: int
    schema_version: str
    parser_version: str
    profile: ResumeProfile
    contact: ContactInfo | None = None
