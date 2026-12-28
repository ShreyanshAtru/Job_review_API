"""Evidence-grounded semantic JD comparison and edit suggestions via an LLM."""

import json
import logging
import re
import time

from pydantic import ValidationError

from talent_api.core.config import Settings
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


class ResumeCoachService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def review(
        self,
        profile_json: dict,
        evidence_hits: list[SearchHit],
        job_description: str,
    ) -> tuple[LLMComparisonSummary | None, str]:
        if not self._settings.llm_api_key:
            logger.warning(
                "AI review skipped (unconfigured) | falling back to rule-based comparison (set PUTER_AUTH_TOKEN or LLM_API_KEY)"
            )
            return None, "unconfigured"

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
            duration_ms = int((time.perf_counter() - started) * 1000)
            logger.info(
                "AI review ok | model=%s duration_ms=%d stay=%d updates=%d missing=%d",
                client.model,
                duration_ms,
                len(summary.good_to_stay),
                len(summary.suggested_updates),
                len(summary.missing_requirements),
            )
            return summary, "ok"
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
            return None, "failed"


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
