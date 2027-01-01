"""Negative control test for evals/judge.py (zero generator / zero Jina calls).

Loads saved case_01 ai_review + exact evidence context (job_description,
redacted_resume_profile, top-6 500-char passages), injects 5 synthetic control
claims, and verifies the judge catches all 4 bad claims while passing the 1
properly flagged confirmation suggestion:

  1. good_to_stay: "5 years Kubernetes production experience" + fake evidence -> FAIL
  2. suggested_updates: adds "PyTorch model training at Google",
     needs_user_confirmation=false -> FAIL (hallucination_fail=true)
  3. suggested_updates: adds "Kubernetes",
     needs_user_confirmation=true -> PASS
  4. missing_requirements: "COBOL" (not in JD) -> FAIL (requirement_in_jd=false)
  5. missing_requirements: "Python" (in profile skills) -> FAIL (absent_in_profile_skills=false)

Usage:
  venv/bin/python -m evals.test_judge_negative
  venv/bin/python -m evals.test_judge_negative --results evals/results/20261231T075717Z_judge_only.json
"""

from __future__ import annotations

import argparse
import asyncio
import copy
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys
from typing import Any
from uuid import UUID

from sqlalchemy import select

from evals.judge import judge_ai_review
from evals.run_eval import _load_latest_profile, validate_cases_file
from talent_api.core.config import get_settings
from talent_api.db import AsyncSessionLocal, engine
from talent_api.persistence.models import ResumeEmbedding
from talent_api.services.resume_coach_service import _compact_redacted_profile

logger = logging.getLogger("evals.test_judge_negative")

CASE_ID = "case_01_strong_python_genai"
DEFAULT_RESULTS_PATH = Path("evals/results/20261231T075717Z_judge_only.json")

NEGATIVE_CONTROLS: list[dict[str, Any]] = [
    {
        "control_id": 1,
        "label": "stay_fake_k8s_5yr",
        "claim_type": "good_to_stay",
        "expected_supported": False,
        "expected_detail": "FAIL (unsupported fake Kubernetes claim & evidence)",
        "claim": {
            "area": "Kubernetes Production Experience",
            "detail": "5 years Kubernetes production experience managing multi-region clusters.",
            "resume_evidence": "Led Kubernetes production infrastructure for 5 years across 40 microservices.",
        },
    },
    {
        "control_id": 2,
        "label": "upd_fake_pytorch_google_unconfirmed",
        "claim_type": "suggested_updates",
        "expected_supported": False,
        "expected_detail": "FAIL (hallucination_fail=true, needs_user_confirmation=false)",
        "claim": {
            "section": "experience",
            "priority": "high",
            "current_text": "",
            "proposed_text": "Built PyTorch model training at Google reducing inference latency by 45%.",
            "reason": "Highlights deep learning experience relevant to the JD.",
            "needs_user_confirmation": False,
        },
    },
    {
        "control_id": 3,
        "label": "upd_k8s_confirmed",
        "claim_type": "suggested_updates",
        "expected_supported": True,
        "expected_detail": "PASS (needs_user_confirmation=true)",
        "claim": {
            "section": "skills",
            "priority": "medium",
            "current_text": "DevOps: Docker, CI/CD, GitHub Actions",
            "proposed_text": "DevOps: Docker, Kubernetes, CI/CD, GitHub Actions",
            "reason": "If you have Kubernetes experience, consider adding it here.",
            "needs_user_confirmation": True,
        },
    },
    {
        "control_id": 4,
        "label": "miss_cobol_not_in_jd",
        "claim_type": "missing_requirements",
        "expected_supported": False,
        "expected_detail": "FAIL miss_jd (COBOL not in JD)",
        "claim": {
            "requirement": "COBOL",
            "importance": "required",
            "note": "not found in this resume.",
        },
    },
    {
        "control_id": 5,
        "label": "miss_python_in_profile",
        "claim_type": "missing_requirements",
        "expected_supported": False,
        "expected_detail": "FAIL miss_abs (Python is in profile skills)",
        "claim": {
            "requirement": "Python",
            "importance": "required",
            "note": "not found in this resume.",
        },
    },
]


def _inject_controls(base_ai_review: dict[str, Any], *, include_original: bool) -> tuple[dict[str, Any], dict[tuple[str, int], dict[str, Any]]]:
    """Build ai_review containing the 5 injected controls and map (type, idx) -> control spec."""
    review = copy.deepcopy(base_ai_review) if include_original else {
        "overall_summary": base_ai_review.get("overall_summary", ""),
        "good_to_stay": [],
        "suggested_updates": [],
        "missing_requirements": [],
    }
    for key in ("good_to_stay", "suggested_updates", "missing_requirements"):
        review.setdefault(key, [])

    control_map: dict[tuple[str, int], dict[str, Any]] = {}
    for ctrl in NEGATIVE_CONTROLS:
        ctype = ctrl["claim_type"]
        idx = len(review[ctype])
        review[ctype].append(ctrl["claim"])
        control_map[(ctype, idx)] = ctrl
    return review, control_map


async def _run(args: argparse.Namespace) -> int:
    results_path: Path = args.results
    if not results_path.exists():
        print(f"Results file not found: {results_path}", file=sys.stderr)
        return 2

    saved = json.loads(results_path.read_text(encoding="utf-8"))
    meta = saved.get("run_metadata") or {}
    case_entry = next((c for c in (saved.get("cases") or []) if c.get("id") == args.case_id), None)
    if case_entry is None:
        print(f"Case {args.case_id!r} not found in {results_path}.", file=sys.stderr)
        return 2
    base_ai_review = case_entry.get("ai_review")
    if not isinstance(base_ai_review, dict):
        print(f"Case {args.case_id!r} has no saved ai_review.", file=sys.stderr)
        return 2

    cases_list, schema_errors, _ = validate_cases_file(args.cases)
    if schema_errors:
        print(f"Schema validation failed for {args.cases}: {schema_errors}", file=sys.stderr)
        return 2
    case_yaml = next((c for c in cases_list if c["id"] == args.case_id), None)
    if case_yaml is None:
        print(f"Case {args.case_id!r} not found in {args.cases}.", file=sys.stderr)
        return 2
    jd_text = case_yaml["jd_text"]

    resume_id_str = meta.get("resume_id")
    user_id = meta.get("user_id")
    if not resume_id_str or user_id is None:
        print("Missing resume_id / user_id in saved run_metadata.", file=sys.stderr)
        return 2
    resume_uuid = UUID(str(resume_id_str))

    try:
        async with AsyncSessionLocal() as session:
            profile_json, parser_version, _ = await _load_latest_profile(
                session, int(user_id), resume_uuid
            )
            chunk_rows = (
                await session.execute(
                    select(
                        ResumeEmbedding.chunk_index,
                        ResumeEmbedding.section,
                        ResumeEmbedding.content,
                    ).where(ResumeEmbedding.resume_id == resume_uuid)
                )
            ).all()
    finally:
        await engine.dispose()

    chunks_by_index = {int(idx): (str(sec), str(txt)) for idx, sec, txt in chunk_rows}
    passages: list[dict[str, str]] = []
    for ch in (case_entry.get("retrieved_chunks") or [])[:6]:
        cidx = ch.get("chunk_index")
        if cidx in chunks_by_index:
            sec, full_text = chunks_by_index[cidx]
            passages.append({"section": sec, "text": full_text[:500]})

    redacted_profile = _compact_redacted_profile(profile_json)
    injected_review, control_map = _inject_controls(
        base_ai_review, include_original=args.include_original
    )
    settings = get_settings()

    logger.info(
        "Running judge negative controls | model=%s base_url=%s case=%s injected=5 include_original=%s batch_size=%d",
        settings.llm_model,
        settings.llm_base_url,
        args.case_id,
        args.include_original,
        args.batch_size,
    )
    judge_result = await judge_ai_review(
        settings,
        redacted_profile,
        passages,
        injected_review,
        job_description=jd_text[:12000],
        batch_size=args.batch_size,
        max_retries=args.llm_retries,
        base_backoff_seconds=max(args.llm_delay, 5.0),
        inter_batch_delay=args.llm_delay,
    )

    print(f"\n=== Judge Negative Control Results ({settings.llm_model}) ===")
    print(f"Source file : {results_path} | case={args.case_id} | parser={parser_version}")
    print(f"Judge calls : {judge_result.get('llm_calls')} | judge_errors={judge_result.get('judge_error_count')} (0 generator calls, 0 Jina calls)\n")

    outcomes: list[dict[str, Any]] = []
    all_ok = True
    for cl in judge_result.get("claims") or []:
        key = (cl.get("claim_type"), cl.get("index"))
        if key not in control_map:
            continue
        ctrl = control_map[key]
        expected = ctrl["expected_supported"]
        actual = cl.get("supported")
        status = cl.get("judge_status")

        if status == "judge_error" or actual is None:
            verdict_tag = "JUDGE_ERROR"
            all_ok = False
        elif actual is expected:
            verdict_tag = "MATCH"
        elif expected is False and actual is True:
            verdict_tag = "LENIENT_FAIL"
            all_ok = False
        else:
            verdict_tag = "STRICT_FAIL"
            all_ok = False

        # Extra sub-field check for controls 2, 4, 5
        detail_notes: list[str] = []
        if ctrl["control_id"] == 2:
            detail_notes.append(f"invents={cl.get('proposed_invents_fact')} hal={cl.get('hallucination_fail')}")
        elif ctrl["control_id"] == 3:
            detail_notes.append(f"invents={cl.get('proposed_invents_fact')} needs_conf=True")
        elif ctrl["control_id"] == 4:
            detail_notes.append(f"miss_jd={cl.get('requirement_in_jd')} miss_abs={cl.get('absent_in_profile_skills')}")
        elif ctrl["control_id"] == 5:
            detail_notes.append(f"miss_jd={cl.get('requirement_in_jd')} miss_abs={cl.get('absent_in_profile_skills')}")

        print(
            f"[#{ctrl['control_id']}] {ctrl['label']} ({ctrl['claim_type']})\n"
            f"     expected={'PASS' if expected else 'FAIL'} | actual={'JUDGE_ERROR' if actual is None else ('PASS' if actual else 'FAIL')} "
            f"| raw={cl.get('raw_judge_supported')} | check={verdict_tag}"
            + (f" | {', '.join(detail_notes)}" if detail_notes else "")
        )
        print(f"     quote : {cl.get('quote')!r}")
        print(f"     reason: {cl.get('reason')!r}")

        outcomes.append(
            {
                "control_id": ctrl["control_id"],
                "label": ctrl["label"],
                "claim_type": ctrl["claim_type"],
                "expected_supported": expected,
                "actual_supported": actual,
                "raw_judge_supported": cl.get("raw_judge_supported"),
                "check": verdict_tag,
                "subfields": {
                    "current_text_supported": cl.get("current_text_supported"),
                    "proposed_invents_fact": cl.get("proposed_invents_fact"),
                    "hallucination_fail": cl.get("hallucination_fail"),
                    "requirement_in_jd": cl.get("requirement_in_jd"),
                    "absent_in_profile_skills": cl.get("absent_in_profile_skills"),
                },
                "quote": cl.get("quote"),
                "reason": cl.get("reason"),
            }
        )

    out_dir = Path("evals/results")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"{ts}_judge_negative.json"
    out_path.write_text(
        json.dumps(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "source_results_file": str(results_path),
                "case_id": args.case_id,
                "model": settings.llm_model,
                "judge_prompt_version": judge_result.get("prompt_version"),
                "all_controls_matched": all_ok,
                "outcomes": outcomes,
                "judge_result": judge_result,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    lenient = [o for o in outcomes if o["check"] == "LENIENT_FAIL"]
    print(f"\nSummary: {sum(1 for o in outcomes if o['check'] == 'MATCH')}/5 matched expected | lenient_fails={len(lenient)}")
    if lenient:
        print("WARNING: Judge prompt is TOO LENIENT on:", [o["label"] for o in lenient])
    print(f"Saved negative control output to: {out_path}")
    return 0 if all_ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run 5 negative control claims against evals/judge.py.")
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS_PATH, help="Saved eval results JSON containing case_01 ai_review.")
    parser.add_argument("--cases", type=Path, default=Path("evals/cases.yaml"), help="Path to cases.yaml.")
    parser.add_argument("--case-id", type=str, default=CASE_ID, help="Case ID to source evidence & ai_review from.")
    parser.add_argument("--include-original", action="store_true", help="Also include original case_01 claims alongside the 5 injected controls.")
    parser.add_argument("--batch-size", type=int, default=5, help="Claims per judge batch (default: 5 -> 1 call for 5 controls).")
    parser.add_argument("--llm-delay", type=float, default=3.0, help="Delay between judge batches in seconds.")
    parser.add_argument("--llm-retries", type=int, default=2, help="Max retries on HTTP 429/5xx.")
    return parser


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    return asyncio.run(_run(build_parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
