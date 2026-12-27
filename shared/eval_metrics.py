"""Shared pure-Python evaluation metrics for resume parsing and JD comparison.

Lives under shared/ so both FastAPI (api/worker) and Django (web) can compute
the same reproducible quality checks without extra dependencies.
"""

import re
from typing import Any

LOCATION_ONLY_RE = re.compile(
    r"^(?:remote|hybrid|on[- ]?site|"
    r"[A-Za-z][A-Za-z .'-]{1,35},\s*[A-Za-z][A-Za-z .'-]{1,35}"
    r"(?:,\s*[A-Za-z]{2,30})?)$",
    re.IGNORECASE,
)
TRUNCATED_END_WORDS = {
    "a", "an", "the", "and", "or", "by", "to", "of", "in", "on", "for", "with",
    "via", "using", "from", "into", "through", "connecting", "supporting",
    "including", "across", "between", "within", "that", "which", "who",
}
SKILL_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 &/()\-]{1,30}:\s+\S")


def evaluate_profile(profile: dict[str, Any], page_text: dict[int, str] | None = None) -> dict[str, Any]:
    """Compute objective extraction-quality metrics and parser anomaly counts."""
    skills = list(profile.get("skills") or [])
    experience = list(profile.get("experience") or [])
    education = list(profile.get("education") or [])
    projects = list(profile.get("projects") or [])
    has_summary = bool(str(profile.get("professional_summary") or "").strip())

    coverage = {
        "summary": has_summary,
        "skills": bool(skills),
        "experience": bool(experience),
        "projects": bool(projects),
        "education": bool(education),
    }
    sections_present = sum(1 for present in coverage.values() if present)

    location_as_title_count = 0
    complete_roles = 0
    truncated_bullet_count = 0
    for role in experience:
        if not isinstance(role, dict):
            continue
        title = str(role.get("title") or "").strip()
        employer = str(role.get("employer") or "").strip()
        has_dates = bool(
            role.get("start_date_text") or role.get("start_date") or role.get("end_date_text") or role.get("end_date")
        )
        achievements = [str(item).strip() for item in (role.get("achievements") or []) if str(item).strip()]
        if title and LOCATION_ONLY_RE.fullmatch(title):
            location_as_title_count += 1
        if title and employer and has_dates and achievements and not LOCATION_ONLY_RE.fullmatch(title):
            complete_roles += 1
        for bullet in achievements:
            last_token = re.sub(r"[^a-z]", "", bullet.split()[-1].casefold()) if bullet.split() else ""
            if last_token in TRUNCATED_END_WORDS:
                truncated_bullet_count += 1

    experience_completeness_pct = (
        round((complete_roles / len(experience)) * 100, 1) if experience else 0.0
    )

    skill_prefix_noise_count = sum(
        1
        for item in skills
        if isinstance(item, dict) and SKILL_PREFIX_RE.match(str(item.get("raw_name") or "").strip())
    )

    seen_edu: dict[tuple[str, str], int] = {}
    for item in education:
        if not isinstance(item, dict):
            continue
        key = (
            str(item.get("institution") or "").strip().casefold(),
            str(item.get("degree") or "").strip().casefold(),
        )
        seen_edu[key] = seen_edu.get(key, 0) + 1
    duplicate_education_count = sum(count - 1 for count in seen_edu.values() if count > 1)

    quote_validity_rate = None
    total_quotes = 0
    valid_quotes = 0
    if page_text:
        normalized_pages = {page: _norm(text) for page, text in page_text.items()}
        for section_items in (skills, experience, education, projects):
            for item in section_items:
                if not isinstance(item, dict):
                    continue
                for ev in item.get("evidence") or []:
                    if not isinstance(ev, dict):
                        continue
                    total_quotes += 1
                    page = normalized_pages.get(ev.get("source_page"))
                    quote = _norm(str(ev.get("evidence_quote") or ""))
                    if page is not None and quote and quote in page:
                        valid_quotes += 1
        quote_validity_rate = round((valid_quotes / total_quotes) * 100, 1) if total_quotes else 100.0

    anomalies: list[str] = []
    if location_as_title_count:
        anomalies.append(
            f"{location_as_title_count} experience role(s) show a location as the job title (re-parse with rules-v2)."
        )
    if skill_prefix_noise_count:
        anomalies.append(
            f"{skill_prefix_noise_count} skill(s) still include category prefixes like 'Languages:' (re-parse recommended)."
        )
    if duplicate_education_count:
        anomalies.append(
            f"{duplicate_education_count} duplicate education row(s) detected (re-parse recommended)."
        )
    if truncated_bullet_count:
        anomalies.append(
            f"{truncated_bullet_count} experience bullet(s) appear cut off mid-sentence (re-parse recommended)."
        )
    if not experience:
        anomalies.append("No experience entries extracted.")
    if not skills:
        anomalies.append("No skills extracted.")

    if location_as_title_count or duplicate_education_count or skill_prefix_noise_count or truncated_bullet_count:
        health_status = "needs_reparse"
    elif not experience or not skills:
        health_status = "incomplete"
    else:
        health_status = "good"

    return {
        "health_status": health_status,
        "sections_present": sections_present,
        "sections_total": len(coverage),
        "section_coverage": coverage,
        "skills_count": len(skills),
        "experience_count": len(experience),
        "projects_count": len(projects),
        "education_count": len(education),
        "experience_completeness_pct": experience_completeness_pct,
        "location_as_title_count": location_as_title_count,
        "skill_prefix_noise_count": skill_prefix_noise_count,
        "duplicate_education_count": duplicate_education_count,
        "truncated_bullet_count": truncated_bullet_count,
        "quote_validity_rate": quote_validity_rate,
        "total_quotes": total_quotes,
        "valid_quotes": valid_quotes,
        "anomalies": anomalies,
    }


def evaluate_match(
    profile: dict[str, Any],
    matched_skills: list[str],
    missing_skills: list[str],
    evidence_hits: list[dict[str, Any]],
    ai_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute objective JD-comparison and AI-quote-grounding metrics."""
    total_jd_skills = len(matched_skills) + len(missing_skills)
    skill_coverage_pct = (
        round((len(matched_skills) / total_jd_skills) * 100, 1) if total_jd_skills else None
    )
    relevances = [
        float(hit.get("relevance"))
        for hit in evidence_hits
        if isinstance(hit, dict) and hit.get("relevance") is not None
    ]
    avg_relevance = round(sum(relevances) / len(relevances), 3) if relevances else None

    corpus = _profile_and_hits_corpus(profile, evidence_hits)
    ai_total_quotes = 0
    ai_grounded_quotes = 0
    ai_unverified_quotes: list[str] = []
    if ai_review and isinstance(ai_review, dict):
        for item in ai_review.get("good_to_stay") or []:
            if not isinstance(item, dict):
                continue
            quote = str(item.get("resume_evidence") or "").strip()
            if not quote:
                continue
            ai_total_quotes += 1
            if _norm(quote) in corpus:
                ai_grounded_quotes += 1
            else:
                ai_unverified_quotes.append(quote[:140])

    ai_quote_grounding_pct = (
        round((ai_grounded_quotes / ai_total_quotes) * 100, 1) if ai_total_quotes else None
    )

    return {
        "matched_skill_count": len(matched_skills),
        "missing_skill_count": len(missing_skills),
        "total_jd_skills": total_jd_skills,
        "skill_coverage_pct": skill_coverage_pct,
        "evidence_hit_count": len(evidence_hits),
        "avg_evidence_relevance": avg_relevance,
        "ai_total_quotes": ai_total_quotes,
        "ai_grounded_quotes": ai_grounded_quotes,
        "ai_quote_grounding_pct": ai_quote_grounding_pct,
        "ai_unverified_quotes": ai_unverified_quotes,
    }


def _profile_and_hits_corpus(profile: dict[str, Any], evidence_hits: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    if profile.get("professional_summary"):
        parts.append(str(profile["professional_summary"]))
    for skill in profile.get("skills") or []:
        if isinstance(skill, dict) and skill.get("raw_name"):
            parts.append(str(skill["raw_name"]))
    for role in profile.get("experience") or []:
        if isinstance(role, dict):
            parts.extend(str(role.get(k) or "") for k in ("title", "employer", "location", "summary"))
            parts.extend(str(b) for b in (role.get("achievements") or []))
    for proj in profile.get("projects") or []:
        if isinstance(proj, dict):
            parts.extend(str(proj.get(k) or "") for k in ("name", "summary"))
    for edu in profile.get("education") or []:
        if isinstance(edu, dict):
            parts.extend(str(edu.get(k) or "") for k in ("institution", "degree", "field_of_study"))
    for hit in evidence_hits:
        if isinstance(hit, dict) and hit.get("content"):
            parts.append(str(hit["content"]))
    return _norm(" ".join(parts))


def _norm(value: str) -> str:
    return " ".join(value.casefold().split())
