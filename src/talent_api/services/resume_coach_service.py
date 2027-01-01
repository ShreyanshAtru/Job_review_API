"""Evidence-grounded semantic JD comparison and edit suggestions via an LLM."""

import hashlib
import json
import logging
import re
import time

from pydantic import ValidationError

from talent_api.core.config import Settings
from talent_api.domain.jd_requirements import extract_known_skills
from talent_api.schemas.retrieval import LLMComparisonSummary, SearchHit
from talent_api.services.llm_client import LLMClientError, OpenAICompatibleLLMClient

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a careful, truthful resume coach comparing a candidate's redacted resume against a job description.

Strict rules:
1. NEVER invent employers, titles, dates, metrics, degrees, certifications, that are not in the resume.
2. Separate what is ALREADY STRONG ("good_to_stay") from ONLY the specific items that actually need an update ("suggested_updates") and requirements not found in this resume ("missing_requirements").
3. Compare semantically: if a resume bullet clearly demonstrates a requirement using different wording, count it as "good_to_stay" with a short quote in "resume_evidence".
4. For "missing_requirements", always describe them as "not found in this resume" — never assume the candidate lacks the skill. Classify importance as "required", "preferred", or "uncertain".
5. For "suggested_updates", suggest concise, grounded wording improvements (especially for "summary", "experience", or "skills") using only facts already present in the resume. Set "needs_user_confirmation": true whenever the suggestion references something the candidate must verify.
6. Return ONLY valid JSON matching this exact schema (no markdown fences, no commentary):
{
  "overall_summary": "1-2 neutral sentences summarizing fit without a numeric score or hiring verdict.",
  "good_to_stay": [
    {"area": "short heading", "detail": "why it aligns", "resume_evidence": "short quote from resume"}
  ],
  "suggested_updates": [
    {
      "section": "summary|skills|experience|projects|education",
      "priority": "high|medium|low",
      "current_text": "existing text or empty string if missing",
      "proposed_text": "grounded improved wording",
      "reason": "brief explanation tied to the JD",
      "needs_user_confirmation": false
    }
  ],
  "missing_requirements": [
    {"requirement": "short requirement", "importance": "required|preferred|uncertain", "note": "not found in this resume..."}
  ]
}"""


def coach_prompt_version(prefix: str = "coach_v1") -> str:
    digest = hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}:{digest}"


def _norm_guardrail_text(text: str) -> str:
    lowered = str(text or "").casefold()
    cleaned = re.sub(r"[^a-z0-9+#\s]", " ", lowered)
    return " ".join(cleaned.split())


def _fuzzy_matches_chunks(text: str, chunk_norm: str, chunk_tokens: set[str]) -> bool:
    """Return True if normalized text is a substring or has token overlap >= 0.8."""
    cleaned = str(text or "").strip().strip('"\'“”‘’')
    if not cleaned:
        return False
    cleaned = re.sub(
        r"^(?:skills|summary|professional summary|experience|projects|education|ai/ml|frameworks|languages|databases|cloud|devops)\s*:\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    fragments = [
        _norm_guardrail_text(f)
        for f in re.split(r"\.{3}|…|;", cleaned)
        if _norm_guardrail_text(f)
    ]
    if not fragments:
        return False
    for frag in fragments:
        if frag in chunk_norm:
            continue
        ftokens = set(frag.split())
        if not ftokens:
            return False
        overlap = len(ftokens & chunk_tokens) / len(ftokens)
        if overlap < 0.8:
            return False
    return True


def apply_ai_review_guardrails(
    summary: LLMComparisonSummary,
    *,
    chunk_texts: list[str],
    present_skills: set[str] | list[str],
    jd_skills: set[str] | list[str],
    job_description: str = "",
) -> tuple[LLMComparisonSummary, list[str]]:
    """Apply runtime faithfulness guardrails after ai_review generation.

    Rules:
    1. good_to_stay.resume_evidence and non-empty suggested_updates.current_text
       must fuzzy-match resume chunk text (substring or token overlap >= 0.8);
       otherwise drop the claim and add flag 'evidence_dropped'.
    2. suggested_updates.proposed_text containing any canonical skill NOT in
       present_skills with needs_user_confirmation=false -> force
       needs_user_confirmation=true and add flag 'invention_forced'.
    3. missing_requirements whose extracted canonical skill(s) are NOT in
       jd_skills OR ARE already in present_skills -> drop and add flag
       'missing_invalid'.
    4. jd_skills empty and len(job_description.strip()) > 500 -> add flag
       'jd_parse_failed'.
    """
    flags: set[str] = set()
    chunk_norm = _norm_guardrail_text(" ".join(chunk_texts))
    chunk_tokens = set(chunk_norm.split())
    present_norm = {s.casefold() for s in present_skills if s}
    jd_norm = {s.casefold() for s in jd_skills if s}

    if not jd_norm and len(job_description.strip()) > 500:
        flags.add("jd_parse_failed")

    # 1. Filter good_to_stay by fuzzy chunk match on resume_evidence.
    kept_stay = []
    for item in summary.good_to_stay:
        if _fuzzy_matches_chunks(item.resume_evidence, chunk_norm, chunk_tokens):
            kept_stay.append(item)
        else:
            flags.add("evidence_dropped")

    # 1 & 2. Filter suggested_updates by current_text + force confirmation on new skills.
    kept_updates = []
    for item in summary.suggested_updates:
        if item.current_text.strip() and not _fuzzy_matches_chunks(item.current_text, chunk_norm, chunk_tokens):
            flags.add("evidence_dropped")
            continue
        proposed_skills = extract_known_skills(item.proposed_text)
        has_new_skill = any(sk.casefold() not in present_norm for sk in proposed_skills)
        if has_new_skill and not item.needs_user_confirmation:
            item = item.model_copy(update={"needs_user_confirmation": True})
            flags.add("invention_forced")
        kept_updates.append(item)

    # 3. Filter missing_requirements against JD skills, JD text, & profile skills.
    jd_text_norm = _norm_guardrail_text(job_description)
    jd_text_tokens = set(jd_text_norm.split())
    kept_missing = []
    for item in summary.missing_requirements:
        req_skills = extract_known_skills(item.requirement)
        if req_skills:
            not_in_jd = any(sk.casefold() not in jd_norm for sk in req_skills)
            already_in_profile = any(sk.casefold() in present_norm for sk in req_skills)
            if not_in_jd or already_in_profile:
                flags.add("missing_invalid")
                continue
        elif jd_text_norm:
            # Non-alias requirement (e.g. fake "COBOL"): must have at least one stem/token hit in JD text.
            req_tokens = [t for t in _norm_guardrail_text(item.requirement).split() if len(t) >= 3]
            if req_tokens and not any(t[:5] in jd_text_norm or t in jd_text_tokens for t in req_tokens):
                flags.add("missing_invalid")
                continue
        kept_missing.append(item)

    guarded = summary.model_copy(
        update={
            "good_to_stay": kept_stay,
            "suggested_updates": kept_updates,
            "missing_requirements": kept_missing,
        }
    )
    return guarded, sorted(flags)


class ResumeCoachService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def review(
        self,
        profile_json: dict,
        evidence_hits: list[SearchHit],
        job_description: str,
        *,
        chunk_texts: list[str] | None = None,
        present_skills: set[str] | None = None,
        jd_skills: set[str] | None = None,
    ) -> tuple[LLMComparisonSummary | None, str]:
        summary, status, _flags = await self.review_with_guardrails(
            profile_json,
            evidence_hits,
            job_description,
            chunk_texts=chunk_texts,
            present_skills=present_skills,
            jd_skills=jd_skills,
        )
        return summary, status

    async def review_with_guardrails(
        self,
        profile_json: dict,
        evidence_hits: list[SearchHit],
        job_description: str,
        *,
        chunk_texts: list[str] | None = None,
        present_skills: set[str] | None = None,
        jd_skills: set[str] | None = None,
    ) -> tuple[LLMComparisonSummary | None, str, list[str]]:
        if not self._settings.llm_api_key:
            logger.warning(
                "AI review skipped (unconfigured) | falling back to rule-based comparison (set PUTER_AUTH_TOKEN or LLM_API_KEY)"
            )
            return None, "unconfigured", []

        started = time.perf_counter()
        redacted_resume = _compact_redacted_profile(profile_json)
        evidence_excerpt = [
            {"section": hit.section, "text": hit.content[:500]}
            for hit in evidence_hits[:6]
        ]
        user_prompt = json.dumps(
            {
                "job_description": job_description[:12000],
                "redacted_resume_profile": redacted_resume,
                "relevant_resume_passages": evidence_excerpt,
            },
            ensure_ascii=False,
        )

        client = OpenAICompatibleLLMClient(self._settings)
        try:
            raw_output = await client.complete_json(SYSTEM_PROMPT, user_prompt)
            payload = _parse_json_object(raw_output)
            payload["model"] = client.model
            summary = LLMComparisonSummary.model_validate(payload)
            guardrail_flags: list[str] = []
            if present_skills is not None or chunk_texts is not None or jd_skills is not None:
                effective_chunks = chunk_texts if chunk_texts is not None else [h.content for h in evidence_hits]
                effective_present = present_skills if present_skills is not None else {
                    str(item.get("raw_name") or "").strip()
                    for item in (profile_json.get("skills") or [])
                    if isinstance(item, dict) and str(item.get("raw_name") or "").strip()
                }
                effective_jd = jd_skills if jd_skills is not None else extract_known_skills(job_description)
                summary, guardrail_flags = apply_ai_review_guardrails(
                    summary,
                    chunk_texts=effective_chunks,
                    present_skills=effective_present,
                    jd_skills=effective_jd,
                    job_description=job_description,
                )
            duration_ms = int((time.perf_counter() - started) * 1000)
            logger.info(
                "AI review ok | model=%s duration_ms=%d stay=%d updates=%d missing=%d flags=%s",
                client.model,
                duration_ms,
                len(summary.good_to_stay),
                len(summary.suggested_updates),
                len(summary.missing_requirements),
                guardrail_flags or "none",
            )
            return summary, "ok", guardrail_flags
        except (LLMClientError, ValueError, ValidationError) as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            detail = str(exc) if isinstance(exc, LLMClientError) else type(exc).__name__
            logger.warning(
                "AI review failed | model=%s duration_ms=%d error=%s detail=%s | falling back to rule-based comparison",
                client.model,
                duration_ms,
                type(exc).__name__,
                detail,
            )
            return None, "failed", []


def _compact_redacted_profile(profile_json: dict) -> dict:
    """Drop contact details and bulky evidence arrays before sending to an LLM."""
    return {
        "professional_summary": profile_json.get("professional_summary"),
        "skills": [
            item.get("raw_name")
            for item in (profile_json.get("skills") or [])
            if isinstance(item, dict) and item.get("raw_name")
        ][:60],
        "experience": [
            {
                "title": role.get("title"),
                "employer": role.get("employer"),
                "start_date": role.get("start_date_text") or role.get("start_date"),
                "end_date": "Present" if role.get("is_current") else (role.get("end_date_text") or role.get("end_date")),
                "achievements": (role.get("achievements") or [])[:8],
            }
            for role in (profile_json.get("experience") or [])
            if isinstance(role, dict)
        ][:12],
        "projects": [
            {
                "name": proj.get("name"),
                "summary": proj.get("summary"),
                "skills": proj.get("skills") or [],
            }
            for proj in (profile_json.get("projects") or [])
            if isinstance(proj, dict)
        ][:8],
        "education": [
            {
                "institution": edu.get("institution"),
                "degree": edu.get("degree"),
                "field_of_study": edu.get("field_of_study"),
                "dates": " - ".join(
                    str(v) for v in (edu.get("start_date_text") or edu.get("start_date"), edu.get("end_date_text") or edu.get("end_date")) if v
                ),
            }
            for edu in (profile_json.get("education") or [])
            if isinstance(edu, dict)
        ][:6],
    }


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
            raise ValueError("No JSON object found in LLM output.")
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("LLM output JSON must be an object.")
    return parsed
