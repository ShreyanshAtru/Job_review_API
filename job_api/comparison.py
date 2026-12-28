"""Deterministic 'good to stay' vs 'needs update' summary for JD comparisons."""

import re


def build_comparison_review(profile: dict, match: dict) -> dict:
    matched_skills = list(match.get("matched_skills") or [])
    missing_skills = list(match.get("skills_to_review") or [])
    evidence = list(match.get("evidence") or [])

    raw_skills = [
        (item.get("raw_name") or "").strip()
        for item in (profile.get("skills") or [])
        if (item.get("raw_name") or "").strip()
    ]
    canon_skills = [
        (item.get("canonical_name") or item.get("raw_name") or "").strip().casefold()
        for item in (profile.get("skills") or [])
        if (item.get("raw_name") or "").strip()
    ]

    matched_keys = {skill.casefold() for skill in matched_skills}
    prioritized_preview: list[str] = []
    other_preview: list[str] = []
    for raw, canon in zip(raw_skills, canon_skills):
        if canon in matched_keys or raw.casefold() in matched_keys:
            prioritized_preview.append(raw)
        else:
            other_preview.append(raw)
    suggested_skills = [*prioritized_preview, *other_preview]
    skills_reorder_needed = bool(
        matched_skills
        and raw_skills
        and [skill.casefold() for skill in raw_skills[: len(prioritized_preview)]]
        != [skill.casefold() for skill in prioritized_preview]
    )

    summary_text = " ".join(str(profile.get("professional_summary") or "").split())
    summary_present_skills = [
        skill for skill in matched_skills if _contains_term(summary_text, skill)
    ]
    summary_missing_skills = [
        skill for skill in matched_skills if skill not in summary_present_skills
    ]
    if not summary_text:
        summary_status = "missing"
    elif summary_missing_skills:
        summary_status = "needs_update"
    else:
        summary_status = "good"

    profile_warnings: list[str] = []
    if not (profile.get("experience") or []):
        profile_warnings.append(
            "No experience entries were extracted by the current parser. Review your parsed profile before downloading the DOCX."
        )
    if not raw_skills:
        profile_warnings.append(
            "No skills list was extracted by the current parser. Check your parsed profile to verify what was captured."
        )
    if not (profile.get("education") or []):
        profile_warnings.append(
            "No education entries were extracted by the current parser. Review your parsed profile if your resume includes education."
        )

    good_to_stay_count = (
        (1 if matched_skills else 0)
        + (1 if evidence else 0)
        + (1 if summary_status == "good" and summary_text else 0)
    )
    needs_update_count = (
        len(missing_skills)
        + (1 if skills_reorder_needed else 0)
        + (1 if summary_status in {"missing", "needs_update"} and (matched_skills or not summary_text) else 0)
        + len(profile_warnings)
    )

    return {
        "matched_skills": matched_skills,
        "missing_skills": missing_skills,
        "evidence": evidence,
        "summary_text": summary_text,
        "summary_status": summary_status,
        "summary_present_skills": summary_present_skills,
        "summary_missing_skills": summary_missing_skills,
        "skills_reorder_needed": skills_reorder_needed,
        "current_top_skills": raw_skills[:8],
        "suggested_top_skills": suggested_skills[:8],
        "profile_warnings": profile_warnings,
        "has_profile_gaps": bool(profile_warnings),
        "good_to_stay_count": good_to_stay_count,
        "needs_update_count": needs_update_count,
    }


def _contains_term(text: str, term: str) -> bool:
    if not text or not term:
        return False
    pattern = rf"(?<![\w+#]){re.escape(term)}(?![\w+#]|\.[A-Za-z0-9])"
    return bool(re.search(pattern, text, re.IGNORECASE))
