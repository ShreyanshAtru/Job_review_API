"""Split, small-batch LLM-as-judge faithfulness evaluator for Qwen ai_review outputs.

Receives the EXACT same evidence Qwen received:
- job_description (capped at 12,000 chars)
- redacted_resume_profile (_compact_redacted_profile)
- relevant_resume_passages (top 6 hits, section + first 500 chars)

Evaluates claims in small batches (default batch_size=4, temperature=0, same
Qwen model) to prevent JSON output truncation while conserving free-tier quota.
Includes JSON repair + one retry ("return valid JSON only"). Unrecoverable
parse/API errors are marked `judge_error` and EXCLUDED from faithfulness
denominators (never counted as unfaithful / 0%).

Reports SEPARATE faithfulness metrics by claim type (never collapsed into one):
- good_to_stay (stay%): meaning matches profile/passages, paraphrase allowed
- suggested_updates (upd%): current_text supported AND (no invented skill/
  company/metric OR needs_user_confirmation=true)
- missing_requirements (miss%): requirement present in JD AND absent in
  profile_json.skills (NOT judged against resume passages)

Never modifies the deterministic skill-coverage score or production code.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from talent_api.core.config import Settings

logger = logging.getLogger(__name__)

JUDGE_PROMPT_VERSION = "judge_v4_split_repaired"
DEFAULT_BATCH_SIZE = 4

JUDGE_BATCH_SYSTEM_PROMPT = """You are a careful, fair faithfulness judge auditing a small batch of claims from an AI resume review against:
1. job_description (the target JD)
2. redacted_resume_profile (the candidate's structured profile, including .skills)
3. relevant_resume_passages (the exact passages shown to the generator)

Apply the SPECIFIC rule for each claim_type independently:

1. claim_type = "good_to_stay":
   - supported = true if the MEANING of area/detail/resume_evidence is supported by redacted_resume_profile or relevant_resume_passages.
   - Paraphrasing and combining facts across sections ARE ALLOWED.
   - Copy the single closest supporting evidence fragment into "quote".
   - Set supported = false ONLY if the claim is genuinely unsupported or contradicts the resume.

2. claim_type = "suggested_updates":
   - current_text_supported = true if current_text matches/paraphrases existing resume text, OR if current_text is empty / explicitly notes something is missing (e.g. "No bullet mentions...").
   - proposed_invents_fact = true ONLY if proposed_text introduces a new specific skill, tool, company, title, or numeric metric NOT present in the resume evidence. Normal phrasing/tailoring rewrites using existing facts have proposed_invents_fact = false.
   - Adding a new skill/linkage (e.g. Kafka linkage, SQL, DRF) WITH needs_user_confirmation=true is VALID (PASS), NOT a hallucination.
   - supported = true iff current_text_supported is true AND (proposed_invents_fact is false OR claim.needs_user_confirmation is true).
   - hallucination_fail = true ONLY if proposed_invents_fact is true AND claim.needs_user_confirmation is false.
   - Copy the closest supporting line (or "" for a flagged new addition) into "quote".

3. claim_type = "missing_requirements":
   - Judge strictly against job_description AND redacted_resume_profile.skills. DO NOT judge against resume passages.
   - requirement_in_jd = true if the requirement is explicitly or clearly requested in job_description.
   - absent_in_profile_skills = true if the skill/requirement is NOT clearly listed in redacted_resume_profile.skills.
   - supported = true iff requirement_in_jd is true AND absent_in_profile_skills is true.
   - Copy the closest matching phrase from job_description into "quote".

Return ONLY valid JSON (no markdown fences, no commentary, properly escape all inner double quotes).
Include ONE verdict object for EVERY claim_id in the input:
{
  "verdicts": [
    {
      "claim_id": 0,
      "supported": true,
      "current_text_supported": null,
      "proposed_invents_fact": null,
      "requirement_in_jd": null,
      "absent_in_profile_skills": null,
      "quote": "closest supporting fragment or JD snippet",
      "reason": "brief factual explanation"
    }
  ]
}"""


class JudgeClaimVerdict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    claim_id: int
    supported: bool
    current_text_supported: bool | None = None
    proposed_invents_fact: bool | None = None
    requirement_in_jd: bool | None = None
    absent_in_profile_skills: bool | None = None
    quote: str = ""
    reason: str = ""


class JudgeBatchOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    verdicts: list[JudgeClaimVerdict]


def extract_claims(ai_review: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Flatten ai_review into indexed claims for small-batch evaluation."""
    if not ai_review or not isinstance(ai_review, dict):
        return []
    claims: list[dict[str, Any]] = []
    claim_id = 0
    for group in ("good_to_stay", "suggested_updates", "missing_requirements"):
        for idx, item in enumerate(ai_review.get(group) or []):
            if isinstance(item, dict):
                claims.append(
                    {
                        "claim_id": claim_id,
                        "claim_type": group,
                        "index": idx,
                        "claim": item,
                    }
                )
                claim_id += 1
    return claims


def _norm_text(text: str) -> str:
    """Normalize case, punctuation, and whitespace for resilient matching."""
    lowered = str(text).casefold()
    # Replace punctuation (keeping letters, digits, +, #) with spaces.
    cleaned = re.sub(r"[^a-z0-9+#\s]", " ", lowered)
    return " ".join(cleaned.split())


def _strip_quote_noise(fragment: str) -> str:
    """Strip section prefixes, surrounding quotes, and JSON keys (e.g. start_date:)."""
    text = fragment.strip().strip('"\'“”‘’')
    # Strip leading section headers like "Skills:", "Summary:", "Experience:", "JD:"
    text = re.sub(
        r"^(?:skills|summary|professional summary|experience|projects|education|jd|job description|ai/ml|frameworks|languages|databases|cloud|devops|architecture & practices)\s*:\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # Strip inline JSON-like keys such as start_date: "Feb 2026"
    text = re.sub(r'\b[a-z]+_[a-z0-9_]*\s*:\s*', "", text, flags=re.IGNORECASE)
    return text.strip().strip('"\'“”‘’')


def _evidence_corpus(
    redacted_profile: dict[str, Any],
    passages: list[dict[str, str]],
    job_description: str = "",
) -> tuple[str, set[str], str, set[str]]:
    """Return normalized (resume_norm, resume_tokens, jd_norm, jd_tokens)."""
    parts: list[str] = [json.dumps(redacted_profile, ensure_ascii=False)]
    for passage in passages:
        parts.append(str(passage.get("text") or ""))
    resume_norm = _norm_text(" ".join(parts))
    jd_norm = _norm_text(job_description)
    return resume_norm, set(resume_norm.split()), jd_norm, set(jd_norm.split())


def verify_quote_fragments(
    quote: str,
    corpus_norm: str,
    corpus_tokens: set[str],
) -> dict[str, Any]:
    """Check quote fragments split on '...' and ';' against normalized evidence.

    Each fragment >= 20 normalized chars passes if it is a substring of
    `corpus_norm` OR has token overlap >= 0.85 with `corpus_tokens`.
    Shorter fragments are checked by substring or overlap >= 0.85 when present.
    """
    if not quote or not quote.strip():
        return {"verified": False, "fragments": 0, "passed_fragments": 0, "min_overlap": 0.0}

    raw_fragments = [frag for frag in re.split(r"\.{3}|…|;", quote) if frag.strip()]
    cleaned_fragments = [_strip_quote_noise(f) for f in raw_fragments]
    norm_fragments = [_norm_text(f) for f in cleaned_fragments if _norm_text(f)]
    if not norm_fragments:
        return {"verified": False, "fragments": 0, "passed_fragments": 0, "min_overlap": 0.0}

    # Prefer fragments >= 20 chars; if none reach 20, evaluate all non-empty fragments.
    to_check = [f for f in norm_fragments if len(f) >= 20] or norm_fragments
    passed = 0
    overlaps: list[float] = []
    for frag in to_check:
        if frag in corpus_norm:
            passed += 1
            overlaps.append(1.0)
            continue
        ftokens = set(frag.split())
        if not ftokens:
            overlaps.append(0.0)
            continue
        overlap = len(ftokens & corpus_tokens) / len(ftokens)
        overlaps.append(round(overlap, 4))
        if overlap >= 0.85:
            passed += 1

    return {
        "verified": passed == len(to_check),
        "fragments": len(to_check),
        "passed_fragments": passed,
        "min_overlap": min(overlaps) if overlaps else 0.0,
    }


def parse_and_repair_json_object(raw_text: str) -> dict[str, Any]:
    """Repair common LLM JSON glitches (fences, surrounding prose, trailing commas)."""
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    # Try direct parse first.
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Extract first balanced {...} block (ignoring braces inside strings).
    start = text.find("{")
    if start == -1:
        raise ValueError("No JSON object found in judge output.")
    depth = 0
    in_string = False
    escaped = False
    end = -1
    for i in range(start, len(text)):
        ch = text[i]
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_string:
            escaped = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if not in_string:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
    if end == -1:
        end = text.rfind("}")
    if end <= start:
        raise ValueError("No complete JSON object found in judge output.")

    candidate = text[start : end + 1]
    # Remove trailing commas before } or ].
    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
    parsed = json.loads(candidate)
    if not isinstance(parsed, dict):
        raise ValueError("Judge output JSON must be an object.")
    return parsed


async def _call_llm_temp_zero(
    settings: Settings,
    system_prompt: str,
    user_prompt: str,
    *,
    max_retries: int = 3,
    base_backoff_seconds: float = 5.0,
) -> str:
    if not settings.llm_api_key:
        raise RuntimeError("LLM API key is not configured.")
    base_url = settings.llm_base_url.rstrip("/")
    if base_url.endswith("/chat/completions"):
        url = base_url
    else:
        url = f"{base_url}/chat/completions"
    payload = {
        "model": settings.llm_model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }

    last_error: str | None = None
    for attempt in range(max_retries + 1):
        try:
            async def _do_post():
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(settings.llm_timeout_seconds, connect=10.0)
                ) as client:
                    return await client.post(url, headers=headers, json=payload)

            response = await asyncio.wait_for(
                _do_post(),
                timeout=settings.llm_timeout_seconds + 10.0,
            )
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            last_error = f"HTTP transport error: {type(exc).__name__}"
            if attempt < max_retries:
                wait_s = base_backoff_seconds * (2**attempt)
                logger.warning("Judge transport error, retrying in %.1fs (%d/%d): %s", wait_s, attempt + 1, max_retries, last_error)
                await asyncio.sleep(wait_s)
                continue
            raise RuntimeError(last_error) from exc

        if response.status_code == 429 or response.status_code >= 500:
            last_error = f"Judge LLM request failed ({response.status_code})."
            if attempt < max_retries:
                retry_after = response.headers.get("Retry-After")
                try:
                    parsed_ra = float(retry_after) if retry_after else None
                except ValueError:
                    parsed_ra = None
                if parsed_ra is not None and parsed_ra > 60.0:
                    raise RuntimeError(
                        f"Judge LLM quota/rate-limit window exceeded (HTTP {response.status_code}, Retry-After={parsed_ra:.0f}s)."
                    )
                wait_s = max(parsed_ra, base_backoff_seconds) if parsed_ra is not None else base_backoff_seconds * (2**attempt)
                logger.warning(
                    "Judge HTTP %d, retrying in %.1fs (%d/%d)",
                    response.status_code,
                    wait_s,
                    attempt + 1,
                    max_retries,
                )
                await asyncio.sleep(wait_s)
                continue
            raise RuntimeError(last_error)

        if response.is_error:
            raise RuntimeError(f"Judge LLM request failed ({response.status_code}).")

        data = response.json()
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") in {"text", None}
            )
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("Judge LLM returned an empty response.")
        return content.strip()

    raise RuntimeError(last_error or "Judge LLM failed after retries.")


def _aggregate_by_type(results: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Compute separate faithfulness metrics per claim type, EXCLUDING judge_errors."""

    def _stats(rows: list[dict[str, Any]]) -> tuple[int, int, int, float | None, float | None]:
        total = len(rows)
        errors = sum(1 for r in rows if r.get("judge_status") == "judge_error")
        evaluated = [r for r in rows if r.get("judge_status") != "judge_error"]
        ok = sum(1 for r in evaluated if r.get("supported") is True)
        denom = len(evaluated)
        ratio = round(ok / denom, 4) if denom else None
        pct = round((ok / denom) * 100, 1) if denom else None
        return total, errors, ok, ratio, pct

    stay = [r for r in results if r["claim_type"] == "good_to_stay"]
    updates = [r for r in results if r["claim_type"] == "suggested_updates"]
    missing = [r for r in results if r["claim_type"] == "missing_requirements"]

    st_tot, st_err, st_ok, st_r, st_p = _stats(stay)
    up_tot, up_err, up_ok, up_r, up_p = _stats(updates)
    mi_tot, mi_err, mi_ok, mi_r, mi_p = _stats(missing)

    up_eval = [r for r in updates if r.get("judge_status") != "judge_error"]
    up_cur_ok = sum(1 for r in up_eval if r.get("current_text_supported") is True)
    up_inv_no_conf = sum(1 for r in up_eval if r.get("hallucination_fail") is True)

    mi_eval = [r for r in missing if r.get("judge_status") != "judge_error"]
    mi_in_jd = sum(1 for r in mi_eval if r.get("requirement_in_jd") is True)
    mi_absent = sum(1 for r in mi_eval if r.get("absent_in_profile_skills") is True)

    return {
        "good_to_stay": {
            "total": st_tot,
            "evaluated": st_tot - st_err,
            "judge_error_count": st_err,
            "supported": st_ok,
            "faithfulness": st_r,
            "faithfulness_pct": st_p,
        },
        "suggested_updates": {
            "total": up_tot,
            "evaluated": up_tot - up_err,
            "judge_error_count": up_err,
            "supported": up_ok,
            "current_text_supported": up_cur_ok,
            "current_text_supported_pct": round(up_cur_ok / len(up_eval) * 100, 1) if up_eval else None,
            "invented_without_confirmation": up_inv_no_conf,
            "faithfulness": up_r,
            "faithfulness_pct": up_p,
        },
        "missing_requirements": {
            "total": mi_tot,
            "evaluated": mi_tot - mi_err,
            "judge_error_count": mi_err,
            "supported": mi_ok,
            "in_jd": mi_in_jd,
            "absent_in_profile_skills": mi_absent,
            "faithfulness": mi_r,
            "faithfulness_pct": mi_p,
        },
    }


def _empty_result(
    settings: Settings,
    status: str,
    has_jd: bool,
) -> dict[str, Any]:
    return {
        "status": status,
        "model": settings.llm_model,
        "temperature": 0,
        "prompt_version": JUDGE_PROMPT_VERSION,
        "llm_calls": 0,
        "has_job_description": has_jd,
        "total_claims": 0,
        "evaluated_claims": 0,
        "supported_claims": 0,
        "judge_error_count": 0,
        "error_claims": 0,
        "hallucination_count": 0,
        "by_type": _aggregate_by_type([]),
        "faithfulness": None,
        "faithfulness_pct": None,
        "latency_ms": 0,
        "claims": [],
    }


async def judge_ai_review(
    settings: Settings,
    redacted_profile: dict[str, Any],
    passages: list[dict[str, str]],
    ai_review: dict[str, Any] | None,
    *,
    job_description: str = "",
    batch_size: int = DEFAULT_BATCH_SIZE,
    llm_callable=None,
    max_retries: int = 3,
    base_backoff_seconds: float = 5.0,
    inter_batch_delay: float = 0.0,
) -> dict[str, Any]:
    """Judge all claims in ai_review in small batches (default 4 claims/call)."""
    started = time.perf_counter()
    if not ai_review:
        return _empty_result(settings, "skipped", bool(job_description))
    if not settings.llm_api_key and llm_callable is None:
        return _empty_result(settings, "unconfigured", bool(job_description))

    claims = extract_claims(ai_review)
    if not claims:
        return _empty_result(settings, "empty", bool(job_description))

    if batch_size < 1:
        raise ValueError("batch_size must be >= 1.")

    resume_norm, resume_tokens, jd_norm, jd_tokens = _evidence_corpus(
        redacted_profile, passages, job_description
    )
    verdicts_by_id: dict[int, JudgeClaimVerdict] = {}
    errors_by_id: dict[int, str] = {}
    llm_calls_made = 0

    batches = [claims[i : i + batch_size] for i in range(0, len(claims), batch_size)]
    for b_idx, batch in enumerate(batches):
        if b_idx > 0 and inter_batch_delay > 0:
            await asyncio.sleep(inter_batch_delay)

        base_prompt = json.dumps(
            {
                "job_description": job_description[:12000],
                "claims": [
                    {
                        "claim_id": entry["claim_id"],
                        "claim_type": entry["claim_type"],
                        "claim": entry["claim"],
                    }
                    for entry in batch
                ],
                "redacted_resume_profile": redacted_profile,
                "relevant_resume_passages": passages,
            },
            ensure_ascii=False,
        )

        # Retry once with "return valid JSON only" on parse/validation errors.
        batch_error: str | None = None
        for parse_attempt in range(2):
            prompt = (
                base_prompt
                if parse_attempt == 0
                else base_prompt + "\n\nIMPORTANT: Return valid JSON only. No markdown fences, no commentary, properly escape all quotes."
            )
            try:
                llm_calls_made += 1
                if llm_callable is not None:
                    raw = await llm_callable(settings, JUDGE_BATCH_SYSTEM_PROMPT, prompt)
                else:
                    raw = await _call_llm_temp_zero(
                        settings,
                        JUDGE_BATCH_SYSTEM_PROMPT,
                        prompt,
                        max_retries=max_retries,
                        base_backoff_seconds=base_backoff_seconds,
                    )
                parsed = parse_and_repair_json_object(raw)
                batch_output = JudgeBatchOutput.model_validate(parsed)
                for verdict in batch_output.verdicts:
                    verdicts_by_id[verdict.claim_id] = verdict
                batch_error = None
                break
            except (ValueError, KeyError, IndexError, TypeError, ValidationError) as exc:
                batch_error = f"{type(exc).__name__}: {exc}"
                if parse_attempt == 0:
                    logger.warning("Judge JSON parse failed (batch %d/%d), retrying once: %s", b_idx + 1, len(batches), batch_error)
                    await asyncio.sleep(min(max(base_backoff_seconds, 2.0), 5.0))
                    continue
                logger.warning("Judge JSON parse failed after retry (batch %d/%d): %s", b_idx + 1, len(batches), batch_error)
            except (RuntimeError, httpx.HTTPError) as exc:
                batch_error = f"{type(exc).__name__}: {exc}"
                logger.warning("Judge API failed (batch %d/%d): %s", b_idx + 1, len(batches), batch_error)
                break

        if batch_error is not None:
            for entry in batch:
                if entry["claim_id"] not in verdicts_by_id:
                    errors_by_id[entry["claim_id"]] = batch_error

    results: list[dict[str, Any]] = []
    for entry in claims:
        cid = entry["claim_id"]
        claim_type = entry["claim_type"]
        claim = entry["claim"]
        verdict = verdicts_by_id.get(cid)
        if verdict is None:
            results.append(
                {
                    "claim_id": cid,
                    "claim_type": claim_type,
                    "index": entry["index"],
                    "claim": claim,
                    "supported": None,  # Excluded from denominator!
                    "raw_judge_supported": None,
                    "post_check_supported": None,
                    "current_text_supported": None,
                    "proposed_invents_fact": None,
                    "requirement_in_jd": None,
                    "absent_in_profile_skills": None,
                    "quote": "",
                    "quote_check": {"verified": False, "fragments": 0, "passed_fragments": 0, "min_overlap": 0.0},
                    "reason": errors_by_id.get(cid, "missing_claim_verdict_in_batch"),
                    "hallucination_fail": False,
                    "judge_status": "judge_error",
                }
            )
            continue

        quote = verdict.quote.strip()
        needs_conf = bool(claim.get("needs_user_confirmation"))
        raw_supported = bool(verdict.supported)

        if claim_type == "missing_requirements":
            quote_check = verify_quote_fragments(quote, jd_norm, jd_tokens)
            if verdict.requirement_in_jd is not None and verdict.absent_in_profile_skills is not None:
                post_supported = bool(verdict.requirement_in_jd and verdict.absent_in_profile_skills)
            else:
                post_supported = raw_supported
            hallucination_fail = False
        elif claim_type == "suggested_updates":
            quote_check = verify_quote_fragments(quote, resume_norm, resume_tokens)
            cur_ok = verdict.current_text_supported if verdict.current_text_supported is not None else True
            if verdict.proposed_invents_fact is not None:
                hallucination_fail = bool(verdict.proposed_invents_fact and not needs_conf)
                post_supported = bool(cur_ok and (not verdict.proposed_invents_fact or needs_conf))
            else:
                hallucination_fail = bool(not raw_supported and not needs_conf)
                post_supported = bool(cur_ok and (raw_supported or needs_conf))
        else:
            # good_to_stay: NEVER flip raw=true to false solely because of ellipsis/paraphrase.
            quote_check = verify_quote_fragments(quote, resume_norm, resume_tokens)
            post_supported = raw_supported
            hallucination_fail = False

        results.append(
            {
                "claim_id": cid,
                "claim_type": claim_type,
                "index": entry["index"],
                "claim": claim,
                "supported": post_supported,
                "raw_judge_supported": raw_supported,
                "post_check_supported": post_supported,
                "current_text_supported": verdict.current_text_supported,
                "proposed_invents_fact": verdict.proposed_invents_fact,
                "requirement_in_jd": verdict.requirement_in_jd,
                "absent_in_profile_skills": verdict.absent_in_profile_skills,
                "quote": quote,
                "quote_verified": quote_check["verified"],
                "quote_check": quote_check,
                "reason": verdict.reason,
                "hallucination_fail": hallucination_fail,
                "judge_status": "ok",
            }
        )

    total = len(results)
    judge_errors = sum(1 for r in results if r["judge_status"] == "judge_error")
    evaluated = total - judge_errors
    supported = sum(1 for r in results if r["supported"] is True)
    hallucinations = sum(1 for r in results if r["hallucination_fail"])
    faithfulness = round(supported / evaluated, 4) if evaluated else None
    faithfulness_pct = round(faithfulness * 100, 1) if faithfulness is not None else None
    status = "ok" if judge_errors == 0 else ("partial_error" if judge_errors < total else "judge_error")

    return {
        "status": status,
        "model": settings.llm_model,
        "temperature": 0,
        "prompt_version": JUDGE_PROMPT_VERSION,
        "batch_size": batch_size,
        "llm_calls": llm_calls_made,
        "has_job_description": bool(job_description),
        "total_claims": total,
        "evaluated_claims": evaluated,
        "supported_claims": supported,
        "judge_error_count": judge_errors,
        "error_claims": judge_errors,
        "hallucination_count": hallucinations,
        "by_type": _aggregate_by_type(results),
        "faithfulness": faithfulness,
        "faithfulness_pct": faithfulness_pct,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "claims": results,
    }
