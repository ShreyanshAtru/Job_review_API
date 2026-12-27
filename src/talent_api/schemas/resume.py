from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, computed_field, field_validator, model_validator

from talent_api.domain.experience import total_experience_months
from talent_api.domain.normalization import canonical_skill, normalize_year_month

YearMonth = Annotated[str, StringConstraints(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


def _normalize_input_date(value: object) -> str | None:
    if value is None:
        return None
    normalized = normalize_year_month(value)
    if normalized is not None:
        return normalized
    text = str(value).strip().casefold()
    if text in {"", "present", "current", "now", "unknown", "n/a", "na"}:
        return None
    if len(text) == 4 and text.isdigit():
        return None
    raise ValueError("Date must include a valid month, or be a year/unknown value.")


class EvidenceQuote(StrictModel):
    source_page: int = Field(ge=1)
    evidence_quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5)]


class ContactInfo(StrictModel):
    """Direct identifiers; keep this object out of prompts, vectors, and traces."""

    full_name: str | None = None
    headline: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    linkedin_url: str | None = None
    github_url: str | None = None


class Skill(StrictModel):
    raw_name: NonEmptyText
    category: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[EvidenceQuote] = Field(min_length=1)

    @computed_field
    @property
    def canonical_name(self) -> str:
        return canonical_skill(self.raw_name)


class Experience(StrictModel):
    title: NonEmptyText
    employer: str | None = None
    location: str | None = None
    start_date: YearMonth | None = None
    end_date: YearMonth | None = None
    start_date_text: str | None = None
    end_date_text: str | None = None
    is_current: bool = False
    summary: str | None = None
    achievements: list[str] = Field(default_factory=list)
    evidence: list[EvidenceQuote] = Field(min_length=1)

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def normalize_dates(cls, value: object) -> str | None:
        return _normalize_input_date(value)

    @model_validator(mode="before")
    @classmethod
    def detect_current_role(cls, values: object) -> object:
        if not isinstance(values, dict):
            return values
        values = dict(values)
        end_date = values.get("end_date")
        if isinstance(end_date, str) and end_date.strip().casefold() in {"present", "current", "now"}:
            values.setdefault("end_date_text", end_date)
            values["end_date"] = None
            values["is_current"] = True
        return values

    @model_validator(mode="after")
    def validate_date_range(self) -> "Experience":
        if self.is_current and self.end_date:
            raise ValueError("Current roles must not have an end_date.")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date.")
        return self


class Education(StrictModel):
    institution: NonEmptyText
    degree: str | None = None
    field_of_study: str | None = None
    start_date: YearMonth | None = None
    end_date: YearMonth | None = None
    start_date_text: str | None = None
    end_date_text: str | None = None
    evidence: list[EvidenceQuote] = Field(min_length=1)

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def normalize_dates(cls, value: object) -> str | None:
        return _normalize_input_date(value)

    @model_validator(mode="after")
    def validate_date_range(self) -> "Education":
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date.")
        return self


class Project(StrictModel):
    name: NonEmptyText
    subtitle: str | None = None
    summary: str | None = None
    achievements: list[str] = Field(default_factory=list)
    url: str | None = None
    skills: list[str] = Field(default_factory=list)
    evidence: list[EvidenceQuote] = Field(min_length=1)


class ResumeProfile(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    contact: ContactInfo | None = None
    professional_summary: str | None = None
    skills: list[Skill] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)

    @computed_field
    @property
    def total_experience_months(self) -> int:
        return total_experience_months(self.experience)

    @computed_field
    @property
    def total_experience_years(self) -> float:
        return round(self.total_experience_months / 12, 1)


def _normalize_quote(value: str) -> str:
    return " ".join(value.casefold().split())


def validate_evidence(profile: ResumeProfile, page_text: dict[int, str]) -> list[str]:
    """Return evidence issues when a quoted source span is missing from its page."""
    issues: list[str] = []
    claims: list[tuple[str, list[EvidenceQuote]]] = []
    claims.extend((f"skills[{index}]", item.evidence) for index, item in enumerate(profile.skills))
    claims.extend((f"experience[{index}]", item.evidence) for index, item in enumerate(profile.experience))
    claims.extend((f"education[{index}]", item.evidence) for index, item in enumerate(profile.education))
    claims.extend((f"projects[{index}]", item.evidence) for index, item in enumerate(profile.projects))

    normalized_pages = {page: _normalize_quote(text) for page, text in page_text.items()}
    for claim_name, evidence_items in claims:
        for evidence in evidence_items:
            page = normalized_pages.get(evidence.source_page)
            quote = _normalize_quote(evidence.evidence_quote)
            if page is None or quote not in page:
                issues.append(f"{claim_name}: quote not found on source page {evidence.source_page}")
    return issues
