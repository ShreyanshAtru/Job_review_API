"""Structured LLM-backed resume extraction using strict Pydantic input & output.

Uses the configured OpenAI-compatible LLM (e.g. Puter / Qwen) to extract:
- personal_details (stored privately in encrypted_contact, never indexed in vectors)
- professional_summary
- categorized skills
- work experience (title / employer / location / dates / full bullets)
- projects (name / subtitle / bullets / url)
- deduplicated education

Falls back cleanly to rules-v2 if unconfigured, unreachable, or invalid.
"""

import json
import logging
import re
import time

from pydantic import ValidationError

from talent_api.core.config import Settings
from talent_api.domain.normalization import normalize_year_month
from talent_api.schemas.resume import (
    ContactInfo,
    Education,
    EvidenceQuote,
    Experience,
    Project,
    ResumeProfile,
    Skill,
)
from talent_api.schemas.resume_extraction import (
    ResumeExtractionInput,
    ResumeExtractionOutput,
    ResumeExtractionPageInput,
)
from talent_api.services.llm_client import LLMClientError, OpenAICompatibleLLMClient
from talent_api.services.resume_profile_parser import parse_resume_profile

logger = logging.getLogger(__name__)

PARSE_SYSTEM_PROMPT = """You are a precise resume structure extractor. Convert the provided structured resume input into STRICT JSON matching the exact schema below.

Rules:
1. Extract ONLY facts explicitly present in the provided resume text or known_links. NEVER invent employers, titles, dates, metrics, skills, degrees, contact details, or achievements.
2. Keep every experience bullet COMPLETE and verbatim (merge PDF line wraps into single sentences; never truncate mid-sentence).
3. For each experience role, accurately separate:
   - "title" (job role, e.g. "Backend Developer") — NEVER put a city/location as the title!
   - "employer" (company/organization name, e.g. "Remedo.io")
   - "location" (city/state/country/Remote, e.g. "Noida, India")
   - "start_date_text" / "end_date_text" (e.g. "Feb 2026" / "Present")
   - "is_current" (true only if Present/Current/Now)
   - "achievements" (array of complete bullet strings; do NOT duplicate into summary)
4. For each project, keep the entire project grouped as ONE entry with "name", optional "subtitle", "achievements" bullets, and optional "url".
5. For skills, extract each individual skill cleanly WITHOUT category prefixes in "raw_name" (e.g. raw_name: "Python", category: "Languages"). Preserve the original category grouping from the resume whenever present.
6. For education, output each degree/institution ONCE (never duplicate an undated + dated row).
7. Every item MUST include "source_page" (1-indexed integer) and a short exact "evidence_quote" (>= 5 chars) copied from that page.
8. Return ONLY valid JSON (no markdown fences, no commentary) matching this schema:
{
  "personal_details": {
    "full_name": "string or null",
    "headline": "string or null",
    "email": "string or null",
    "phone": "string or null",
    "location": "string or null",
    "linkedin_url": "https://... or null",
    "github_url": "https://... or null"
  },
  "professional_summary": "string or null",
  "skills": [
    {"raw_name": "Python", "category": "Languages", "source_page": 1, "evidence_quote": "exact text from page"}
  ],
  "experience": [
    {
      "title": "Role Title",
      "employer": "Company Name",
      "location": "City, Country",
      "start_date_text": "Feb 2026",
      "end_date_text": "Present",
      "is_current": true,
      "achievements": ["Complete bullet 1"],
      "source_page": 1,
      "evidence_quote": "exact text from page"
    }
  ],
  "projects": [
    {
      "name": "Project Name",
      "subtitle": "Short tagline or null",
      "achievements": ["Complete bullet 1"],
      "url": "https://... or null",
      "skills": [],
      "source_page": 1,
      "evidence_quote": "exact text from page"
    }
  ],
  "education": [
    {
      "degree": "Bachelor of Technology",
      "field_of_study": "Computer Science or null",
      "institution": "University Name",
      "start_date_text": "Aug 2018",
      "end_date_text": "2022",
      "source_page": 1,
      "evidence_quote": "exact text from page"
    }
  ]
}"""


async def parse_resume_with_llm_or_fallback(
    pages: dict[int, str],
    settings: Settings,
    known_links: list[str] | None = None,
    *,
    fallback_pages: dict[int, str] | None = None,
) -> tuple[ResumeProfile, ContactInfo | None, str]:
    """Parse resume pages with Pydantic-validated LLM I/O; fall back to rules-v2."""
    rules_source = fallback_pages if fallback_pages is not None else pages
    if not settings.llm_api_key:
        logger.warning(
            "LLM resume parse skipped (unconfigured) | falling back to rules-v2"
        )
        return parse_resume_profile(rules_source), None, "rules-v2"

    started = time.perf_counter()
    extraction_input = ResumeExtractionInput(
        resume_pages=[
            ResumeExtractionPageInput(page=page_num, text=text[:12000])
            for page_num, text in sorted(pages.items())
            if text.strip()
        ],
        known_links=[u for u in (known_links or []) if u.startswith(("http://", "https://"))][:40],
    )
    user_prompt = extraction_input.model_dump_json()
    client = OpenAICompatibleLLMClient(settings)
    logger.info(
        "LLM resume parse start | model=%s pages=%d links=%d chars=%d",
        client.model,
        len(extraction_input.resume_pages),
        len(extraction_input.known_links),
        len(user_prompt),
    )

    try:
        raw_output = await client.complete_json(PARSE_SYSTEM_PROMPT, user_prompt)
        raw_data = _parse_json_object(raw_output)
        structured = ResumeExtractionOutput.model_validate(raw_data)
        profile, contact = _to_domain_models(structured, pages)
        if not profile.experience and not profile.skills and not profile.education:
            raise ValueError("LLM returned empty profile sections.")
        parser_version = f"llm:{client.model}"
        duration_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "LLM resume parse ok | parser=%s duration_ms=%d skills=%d exp=%d proj=%d edu=%d contact_found=%s",
            parser_version,
            duration_ms,
            len(profile.skills),
            len(profile.experience),
            len(profile.projects),
            len(profile.education),
            contact is not None,
        )
        return profile, contact, parser_version
    except (LLMClientError, ValueError, ValidationError, KeyError, TypeError) as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        detail = str(exc) if isinstance(exc, LLMClientError) else type(exc).__name__
        logger.warning(
            "LLM resume parse failed | model=%s duration_ms=%d error=%s detail=%s | falling back to rules-v2",
            client.model,
            duration_ms,
            type(exc).__name__,
            detail,
        )
        return parse_resume_profile(rules_source), None, "rules-v2"


def _to_domain_models(
    structured: ResumeExtractionOutput,
    page_text: dict[int, str],
) -> tuple[ResumeProfile, ContactInfo | None]:
    normalized_pages = {p: _norm(t) for p, t in page_text.items()}
    first_page = min(page_text) if page_text else 1

    def resolve_evidence(page: int, quote_raw: str, fallback_hint: str) -> list[EvidenceQuote]:
        page_num = page if page in normalized_pages else first_page
        quote = " ".join(str(quote_raw or "").split())
        if len(quote) >= 5 and _norm(quote) in normalized_pages.get(page_num, ""):
            return [EvidenceQuote(source_page=page_num, evidence_quote=quote)]
        if len(quote) >= 5:
            norm_q = _norm(quote)
            for p_num, p_text in normalized_pages.items():
                if norm_q in p_text:
                    return [EvidenceQuote(source_page=p_num, evidence_quote=quote)]
        hint_norm = _norm(fallback_hint)
        if hint_norm:
            for p_num, raw_text in page_text.items():
                for line in raw_text.splitlines():
                    cleaned = line.strip()
                    if len(cleaned) >= 5 and hint_norm in _norm(cleaned):
                        return [EvidenceQuote(source_page=p_num, evidence_quote=cleaned)]
        raw_first = next(
            (ln.strip() for ln in page_text.get(page_num, "").splitlines() if len(ln.strip()) >= 5),
            "Resume content",
        )
        return [EvidenceQuote(source_page=page_num, evidence_quote=raw_first)]

    pd = structured.personal_details
    contact_dict = {
        "full_name": _clean_opt(pd.full_name),
        "headline": _clean_opt(pd.headline),
        "email": _clean_opt(pd.email),
        "phone": _clean_opt(pd.phone),
        "location": _clean_opt(pd.location),
        "linkedin_url": _safe_http_url(pd.linkedin_url),
        "github_url": _safe_http_url(pd.github_url),
    }
    contact = ContactInfo(**contact_dict) if any(contact_dict.values()) else None

    summary = _clean_opt(structured.professional_summary, limit=2400)

    skills: list[Skill] = []
    seen_skills: set[str] = set()
    for item in structured.skills:
        raw_name = " ".join(item.raw_name.split()).strip()
        category = _clean_opt(item.category, limit=60)
        if ":" in raw_name and len(raw_name.split(":", 1)[0]) <= 32:
            prefix, raw_name = (p.strip() for p in raw_name.split(":", 1))
            if not category:
                category = prefix[:60]
        key = re.sub(r"[^a-z0-9+#.]", "", raw_name.casefold())
        if not raw_name or len(raw_name) > 80 or key in seen_skills:
            continue
        seen_skills.add(key)
        skills.append(
            Skill(
                raw_name=raw_name,
                category=category,
                confidence=0.94,
                evidence=resolve_evidence(item.source_page, item.evidence_quote, raw_name),
            )
        )
        if len(skills) >= 100:
            break

    experience: list[Experience] = []
    for item in structured.experience:
        title = " ".join(item.title.split())[:200]
        if not title:
            continue
        employer = _clean_opt(item.employer, limit=200)
        location = _clean_opt(item.location, limit=120)
        start_text = _clean_opt(item.start_date_text, limit=40)
        end_text = _clean_opt(item.end_date_text, limit=40)
        is_current = bool(item.is_current) or bool(
            end_text and end_text.casefold() in {"present", "current", "now"}
        )
        if is_current and not end_text:
            end_text = "Present"
        start_ym = normalize_year_month(start_text)
        end_ym = None if is_current else normalize_year_month(end_text)
        if start_ym and end_ym and end_ym < start_ym:
            start_ym = end_ym = None
        achievements = [
            " ".join(b.split()) for b in item.achievements if b.strip()
        ][:15]
        experience.append(
            Experience(
                title=title,
                employer=employer,
                location=location,
                start_date=start_ym,
                end_date=end_ym,
                start_date_text=start_text,
                end_date_text=end_text,
                is_current=is_current,
                summary=None,
                achievements=achievements,
                evidence=resolve_evidence(item.source_page, item.evidence_quote, employer or title),
            )
        )

    projects: list[Project] = []
    for item in structured.projects:
        name = " ".join(item.name.split())[:160]
        if not name:
            continue
        subtitle = _clean_opt(item.subtitle, limit=200)
        achievements = [" ".join(b.split()) for b in item.achievements if b.strip()][:10]
        summary_val = _clean_opt(item.summary, limit=1200)
        if summary_val and achievements and _norm(summary_val) == _norm(" ".join(achievements)):
            summary_val = None
        projects.append(
            Project(
                name=name,
                subtitle=subtitle,
                summary=summary_val,
                achievements=achievements,
                url=_safe_http_url(item.url),
                skills=[s.strip()[:60] for s in item.skills if s.strip()][:16],
                evidence=resolve_evidence(item.source_page, item.evidence_quote, name),
            )
        )

    education: list[Education] = []
    seen_edu: set[tuple[str, str]] = set()
    for item in structured.education:
        institution = " ".join(item.institution.split())[:240]
        if not institution:
            continue
        degree = _clean_opt(item.degree, limit=160)
        field = _clean_opt(item.field_of_study, limit=160)
        dedupe_key = (institution.casefold(), (degree or "").casefold())
        if dedupe_key in seen_edu:
            continue
        seen_edu.add(dedupe_key)
        start_text = _clean_opt(item.start_date_text, limit=40)
        end_text = _clean_opt(item.end_date_text, limit=40)
        start_ym = normalize_year_month(start_text)
        end_ym = normalize_year_month(end_text)
        if start_ym and end_ym and end_ym < start_ym:
            start_ym = end_ym = None
        education.append(
            Education(
                institution=institution,
                degree=degree,
                field_of_study=field,
                start_date=start_ym,
                end_date=end_ym,
                start_date_text=start_text,
                end_date_text=end_text,
                evidence=resolve_evidence(item.source_page, item.evidence_quote, institution),
            )
        )

    profile = ResumeProfile(
        contact=None,  # Keep raw PII separate in encrypted_contact, out of vectors/coach prompts.
        professional_summary=summary,
        skills=skills,
        experience=experience,
        education=education,
        projects=projects,
    )
    return profile, contact


def _parse_json_object(raw_text: str) -> dict:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("No JSON object found in LLM parser output.")
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("LLM parser output must be a JSON object.")
    return parsed


def _clean_opt(value: str | None, limit: int = 300) -> str | None:
    if not value:
        return None
    cleaned = " ".join(str(value).split()).strip()[:limit]
    return cleaned or None


def _safe_http_url(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = str(value).strip()[:300]
    return cleaned if cleaned.startswith(("http://", "https://")) else None


def _norm(value: str) -> str:
    return " ".join(value.casefold().split())
