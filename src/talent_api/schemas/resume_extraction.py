"""Strict Pydantic v2 input and output contracts for LLM resume extraction."""

from pydantic import BaseModel, ConfigDict, Field


class ResumeExtractionPageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=24000)


class ResumeExtractionInput(BaseModel):
    """Structured payload sent to the LLM during resume parsing/retrieval."""

    model_config = ConfigDict(extra="forbid")

    resume_pages: list[ResumeExtractionPageInput] = Field(min_length=1)
    known_links: list[str] = Field(default_factory=list, max_length=40)


class PersonalDetailsOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    full_name: str | None = Field(default=None, max_length=160)
    headline: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=60)
    location: str | None = Field(default=None, max_length=160)
    linkedin_url: str | None = Field(default=None, max_length=300)
    github_url: str | None = Field(default=None, max_length=300)


class SkillExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    raw_name: str = Field(min_length=1, max_length=100)
    category: str | None = Field(default=None, max_length=60)
    source_page: int = Field(default=1, ge=1)
    evidence_quote: str = Field(default="", max_length=600)


class ExperienceExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(min_length=1, max_length=200)
    employer: str | None = Field(default=None, max_length=200)
    location: str | None = Field(default=None, max_length=120)
    start_date_text: str | None = Field(default=None, max_length=40)
    end_date_text: str | None = Field(default=None, max_length=40)
    is_current: bool = False
    achievements: list[str] = Field(default_factory=list, max_length=15)
    source_page: int = Field(default=1, ge=1)
    evidence_quote: str = Field(default="", max_length=800)


class ProjectExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=160)
    subtitle: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, max_length=1200)
    achievements: list[str] = Field(default_factory=list, max_length=10)
    url: str | None = Field(default=None, max_length=300)
    skills: list[str] = Field(default_factory=list, max_length=16)
    source_page: int = Field(default=1, ge=1)
    evidence_quote: str = Field(default="", max_length=800)


class EducationExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    degree: str | None = Field(default=None, max_length=160)
    field_of_study: str | None = Field(default=None, max_length=160)
    institution: str = Field(min_length=1, max_length=240)
    start_date_text: str | None = Field(default=None, max_length=40)
    end_date_text: str | None = Field(default=None, max_length=40)
    source_page: int = Field(default=1, ge=1)
    evidence_quote: str = Field(default="", max_length=600)


class ResumeExtractionOutput(BaseModel):
    """Structured resume output validated directly after the LLM responds."""

    model_config = ConfigDict(extra="ignore")

    personal_details: PersonalDetailsOutput = Field(default_factory=PersonalDetailsOutput)
    professional_summary: str | None = Field(default=None, max_length=2400)
    skills: list[SkillExtractionOutput] = Field(default_factory=list, max_length=120)
    experience: list[ExperienceExtractionOutput] = Field(default_factory=list, max_length=30)
    projects: list[ProjectExtractionOutput] = Field(default_factory=list, max_length=20)
    education: list[EducationExtractionOutput] = Field(default_factory=list, max_length=12)
