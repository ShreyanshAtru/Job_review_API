"""Phase 0 offline evaluation runner for Resume RAG + JD Compare.

Calls existing FastAPI service helpers directly (no HTTP server, no Django):
- JinaEmbeddingClient.embed_query (with disk cache keyed by hash of jd_text)
- SQLAlchemy pgvector cosine-distance query (same logic as ResumeRetrievalService.search)
- _known_skills + canonical_skill (same logic as ResumeRetrievalService.match)
- shared.eval_metrics.evaluate_match (deterministic score)
- ResumeCoachService.review + _compact_redacted_profile (skipped under --no-llm)
- evals.judge.judge_ai_review (temperature=0, skipped under --no-llm)

Why ResumeRetrievalService.match() is not called as a single opaque method:
1. match() always invokes ResumeCoachService.review when resume_id is given
   (no skip_llm toggle for --no-llm quota saving).
2. search() calls Jina directly with no embedding cache hook.
3. match() does not return per-stage latency_ms (embed, retrieve, skill_diff, qwen).

Usage:
  venv/bin/python -m evals.run_eval --dry-run
  venv/bin/python -m evals.run_eval --resume-id <UUID> --user-id <INT> --no-llm
  venv/bin/python -m evals.run_eval --resume-id <UUID> --user-id <INT> --repeat 3
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import sys
import time
from typing import Any
from uuid import UUID

import yaml
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from evals.judge import judge_ai_review
from evals.metrics import (
    VALID_CATEGORIES,
    VALID_SECTIONS,
    check_score_in_range,
    compute_relevance_stats,
    compute_retrieval_metrics,
    compute_skill_metrics,
    compute_stability_metrics,
    summarize_results,
)
from evals.report import format_report, format_split_faithfulness_table, save_results_json
from evals.tracing import CHUNKING_VERSION, EvalTracer, compute_prompt_version
from shared.eval_metrics import compute_score_v2, evaluate_match
from talent_api.core.config import Settings, get_settings
from talent_api.db import AsyncSessionLocal, engine
from talent_api.domain.jd_requirements import extract_known_skills, parse_jd_requirements
from talent_api.domain.normalization import is_parser_stale, union_profile_and_chunk_skills
from talent_api.persistence.models import ResumeEmbedding, ResumeProfileVersion, ResumeRecord
from talent_api.schemas.retrieval import SearchHit
from talent_api.services.jina_embeddings import JinaEmbeddingClient
from talent_api.services.resume_coach_service import ResumeCoachService, _compact_redacted_profile
from talent_api.services.resume_retrieval_service import _known_skills

logger = logging.getLogger("evals.run_eval")


def _is_todo(value: Any) -> bool:
    return isinstance(value, str) and value.strip().upper().startswith("TODO")


def validate_cases_file(cases_path: Path) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Validate evals/cases.yaml schema without invoking DB/Jina/Qwen.

    Returns: (cases, schema_errors, todo_warnings).
    """
    if not cases_path.exists():
        return [], [f"Cases file not found: {cases_path}"], []

    try:
        raw = yaml.safe_load(cases_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return [], [f"Invalid YAML in {cases_path}: {exc}"], []

    if not isinstance(raw, dict) or not isinstance(raw.get("cases"), list):
        return [], ["Root must be a mapping with a 'cases' list."], []

    cases = raw["cases"]
    errors: list[str] = []
    todos: list[str] = []
    seen_ids: set[str] = set()

    if not cases:
        errors.append("'cases' list is empty.")

    for idx, case in enumerate(cases, start=1):
        prefix = f"cases[{idx - 1}]"
        if not isinstance(case, dict):
            errors.append(f"{prefix}: must be a mapping.")
            continue

        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id.strip():
            errors.append(f"{prefix}.id: required non-empty string.")
        elif case_id in seen_ids:
            errors.append(f"{prefix}.id: duplicate id '{case_id}'.")
        else:
            seen_ids.add(case_id)
            prefix = f"{prefix} ({case_id})"

        category = case.get("category")
        if category not in VALID_CATEGORIES:
            errors.append(f"{prefix}.category: must be one of {sorted(VALID_CATEGORIES)}, got {category!r}.")

        jd_title = case.get("jd_title")
        if not isinstance(jd_title, str) or not jd_title.strip():
            errors.append(f"{prefix}.jd_title: required non-empty string.")
        elif _is_todo(jd_title):
            todos.append(f"{prefix}.jd_title is TODO placeholder")

        jd_text = case.get("jd_text")
        if not isinstance(jd_text, str) or not jd_text.strip():
            errors.append(f"{prefix}.jd_text: required non-empty string.")
        elif _is_todo(jd_text):
            todos.append(f"{prefix}.jd_text is TODO placeholder")

        expected = case.get("expected")
        if not isinstance(expected, dict):
            errors.append(f"{prefix}.expected: required mapping.")
            continue

        for list_field in ("matched_skills", "missing_skills", "relevant_sections"):
            val = expected.get(list_field)
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                errors.append(f"{prefix}.expected.{list_field}: must be a list of strings.")
                continue
            if any(_is_todo(x) for x in val):
                todos.append(f"{prefix}.expected.{list_field} contains TODO placeholder")
            if list_field == "relevant_sections":
                for sec in val:
                    if not _is_todo(sec) and sec.strip().casefold() not in VALID_SECTIONS:
                        errors.append(
                            f"{prefix}.expected.relevant_sections: invalid section {sec!r} "
                            f"(allowed: {sorted(VALID_SECTIONS)})"
                        )

        score_range = expected.get("score_range")
        if (
            not isinstance(score_range, list)
            or len(score_range) != 2
            or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in score_range)
        ):
            errors.append(f"{prefix}.expected.score_range: must be [min, max] numbers.")
        else:
            lo, hi = float(score_range[0]), float(score_range[1])
            if not (0.0 <= lo <= hi <= 100.0):
                errors.append(f"{prefix}.expected.score_range: must satisfy 0 <= min <= max <= 100.")

    return cases, errors, todos


def _jd_cache_key(jd_text: str, model: str, dimensions: int) -> str:
    payload = f"{model}|{dimensions}|{jd_text}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


async def _get_or_embed_jd(
    jd_text: str,
    settings: Settings,
    cache_dir: Path,
    *,
    use_cache: bool = True,
) -> tuple[list[float], bool, int]:
    """Return (vector, cache_hit, embed_latency_ms) using disk hash cache."""
    started = time.perf_counter()
    key = _jd_cache_key(jd_text, settings.jina_embedding_model, settings.jina_embedding_dimensions)
    cache_file = cache_dir / f"{key}.json"
    if use_cache and cache_file.exists():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        vector = cached.get("embedding")
        if isinstance(vector, list) and len(vector) == settings.jina_embedding_dimensions:
            return vector, True, int((time.perf_counter() - started) * 1000)

    vector = await JinaEmbeddingClient(settings).embed_query(jd_text)
    if use_cache:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps(
                {
                    "hash": key,
                    "model": settings.jina_embedding_model,
                    "dimensions": settings.jina_embedding_dimensions,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "embedding": vector,
                }
            ),
            encoding="utf-8",
        )
    return vector, False, int((time.perf_counter() - started) * 1000)


async def _load_latest_profile(
    session: AsyncSession,
    owner_user_id: int,
    resume_id: UUID,
) -> tuple[dict[str, Any], str, int]:
    """Load owner-scoped latest profile_json, parser_version, and version number."""
    latest_subq = (
        select(
            ResumeProfileVersion.resume_id.label("resume_id"),
            func.max(ResumeProfileVersion.version).label("version"),
        )
        .join(ResumeRecord, ResumeRecord.id == ResumeProfileVersion.resume_id)
        .where(
            ResumeRecord.owner_user_id == owner_user_id,
            ResumeProfileVersion.resume_id == resume_id,
        )
        .group_by(ResumeProfileVersion.resume_id)
        .subquery()
    )
    row = (
        await session.execute(
            select(
                ResumeProfileVersion.profile_json,
                ResumeProfileVersion.parser_version,
                ResumeProfileVersion.version,
            ).join(
                latest_subq,
                (ResumeProfileVersion.resume_id == latest_subq.c.resume_id)
                & (ResumeProfileVersion.version == latest_subq.c.version),
            )
        )
    ).one_or_none()
    if row is None:
        raise ValueError(f"No resume profile found for resume_id={resume_id} and user_id={owner_user_id}.")
    profile_json, parser_version, version = row
    return profile_json or {}, str(parser_version), int(version)


async def _retrieve_chunks(
    session: AsyncSession,
    owner_user_id: int,
    resume_id: UUID,
    vector: list[float],
    top_k: int,
) -> tuple[list[SearchHit], int]:
    """Mirror ResumeRetrievalService.search SQL query with timing."""
    started = time.perf_counter()
    distance = ResumeEmbedding.embedding.cosine_distance(vector)
    stmt = (
        select(ResumeEmbedding, ResumeRecord.display_name, distance.label("distance"))
        .join(ResumeRecord, ResumeRecord.id == ResumeEmbedding.resume_id)
        .where(
            ResumeRecord.owner_user_id == owner_user_id,
            ResumeRecord.id == resume_id,
        )
        .order_by(distance)
        .limit(top_k)
    )
    rows = (await session.execute(stmt)).all()
    hits = [
        SearchHit(
            resume_id=embedding.resume_id,
            display_name=display_name,
            section=embedding.section,
            chunk_index=embedding.chunk_index,
            content=embedding.content,
            relevance=round(max(-1.0, min(1.0, 1.0 - float(distance_value))), 4),
        )
        for embedding, display_name, distance_value in rows
    ]
    return hits, int((time.perf_counter() - started) * 1000)


async def _eval_single_case(
    *,
    session: AsyncSession,
    settings: Settings,
    case: dict[str, Any],
    owner_user_id: int,
    resume_id: UUID,
    profile_json: dict[str, Any],
    all_chunk_texts: list[str],
    parser_version: str,
    prompt_version: str,
    top_k: int,
    no_llm: bool,
    cache_dir: Path,
    repeat_index: int,
    llm_delay: float = 0.0,
    llm_retries: int = 2,
    use_cache: bool = True,
    judge_batch_size: int = 4,
) -> dict[str, Any]:
    case_id = case["id"]
    category = case["category"]
    jd_text = case["jd_text"]
    expected = case["expected"]

    tracer = EvalTracer(
        case_id=case_id,
        category=category,
        resume_id=str(resume_id),
        parser_version=parser_version,
        chunking_version=CHUNKING_VERSION,
        prompt_version=prompt_version,
        repeat_index=repeat_index,
    )

    # 1. Embed JD (cached by SHA-256 hash unless --no-cache)
    vector, cache_hit, embed_ms = await _get_or_embed_jd(
        jd_text, settings, cache_dir, use_cache=use_cache
    )
    tracer.record_span(
        "embed_jd",
        duration_ms=embed_ms,
        attributes={"cache_hit": cache_hit, "model": settings.jina_embedding_model, "jd_chars": len(jd_text)},
    )

    # 2. Retrieve chunks (owner + resume scoped, cosine distance)
    hits, retrieve_ms = await _retrieve_chunks(session, owner_user_id, resume_id, vector, top_k)
    retrieved_sections = [h.section for h in hits]
    relevances = [h.relevance for h in hits]
    rel_stats = compute_relevance_stats(relevances)
    tracer.record_span(
        "retrieve",
        duration_ms=retrieve_ms,
        attributes={
            "top_k": top_k,
            "hits": len(hits),
            "sections": retrieved_sections,
            "max_relevance": rel_stats["max_relevance"],
            "avg_relevance": rel_stats["avg_relevance"],
            "avg_top3_relevance": rel_stats["avg_top3_relevance"],
        },
    )

    # 3. Production deterministic skill union + JD requirement parser v1 + Score v2 Formula B
    skill_started = time.perf_counter()
    present_skills, skill_sources = union_profile_and_chunk_skills(
        profile_json, all_chunk_texts, extract_known_skills
    )
    jd_reqs = parse_jd_requirements(jd_text)
    v2 = compute_score_v2(present_skills, jd_reqs)
    matched_skills = v2["matched_skills"]
    skills_to_review = v2["skills_to_review"]
    score_breakdown = v2["score_breakdown"]
    hit_dicts = [h.model_dump(mode="json") for h in hits]
    prod_match_eval = evaluate_match(
        profile_json,
        matched_skills,
        skills_to_review,
        hit_dicts,
        None,
        score_breakdown=score_breakdown,
    )
    deterministic_score = prod_match_eval["skill_coverage_pct"]
    skill_diff_ms = int((time.perf_counter() - skill_started) * 1000)
    tracer.record_span(
        "skill_diff",
        duration_ms=skill_diff_ms,
        attributes={
            "matched_count": len(matched_skills),
            "missing_count": len(skills_to_review),
            "deterministic_score": deterministic_score,
            "score_version": "v2_formula_b",
            "profile_is_stale": is_parser_stale(parser_version),
            "chunk_scan_added": sum(1 for src in skill_sources.values() if src == "chunk_scan"),
        },
    )

    # 4. Qwen ai_review (skipped when --no-llm)
    ai_review_dict: dict[str, Any] | None = None
    ai_review_status = "skipped"
    qwen_ms = 0
    if not no_llm:
        if llm_delay > 0:
            await asyncio.sleep(llm_delay)
        qwen_started = time.perf_counter()
        coach = ResumeCoachService(settings)
        ai_review_obj, ai_review_status = await coach.review(profile_json, hits, jd_text)
        # Single backoff retry if Qwen returned failed (e.g. free-tier HTTP 429).
        if ai_review_status == "failed" and llm_retries > 0:
            for attempt in range(llm_retries):
                backoff_s = max(llm_delay, 5.0) * (2**attempt)
                logger.warning(
                    "Qwen ai_review failed for %s; sleeping %.1fs before retry %d/%d",
                    case_id,
                    backoff_s,
                    attempt + 1,
                    llm_retries,
                )
                await asyncio.sleep(backoff_s)
                ai_review_obj, ai_review_status = await coach.review(profile_json, hits, jd_text)
                if ai_review_status == "ok":
                    break
        qwen_ms = int((time.perf_counter() - qwen_started) * 1000)
        ai_review_dict = ai_review_obj.model_dump(mode="json") if ai_review_obj is not None else None
        tracer.record_span(
            "qwen_review",
            duration_ms=qwen_ms,
            status=ai_review_status,
            attributes={"model": settings.llm_model},
        )
    else:
        tracer.record_span("qwen_review", duration_ms=0, status="skipped", attributes={"reason": "no_llm"})

    # 5. Batched LLM-as-judge on ai_review only (1 call per case, temperature=0, skipped when --no-llm)
    redacted_profile = _compact_redacted_profile(profile_json)
    evidence_excerpt = [{"section": h.section, "text": h.content[:500]} for h in hits[:6]]
    if not no_llm:
        if ai_review_dict is not None and llm_delay > 0:
            await asyncio.sleep(llm_delay)
        judge_result = await judge_ai_review(
            settings,
            redacted_profile,
            evidence_excerpt,
            ai_review_dict,
            job_description=jd_text[:12000],
            batch_size=judge_batch_size,
            max_retries=llm_retries,
            base_backoff_seconds=max(llm_delay, 5.0),
            inter_batch_delay=llm_delay,
        )
        judge_ms = int(judge_result.get("latency_ms") or 0)
        tracer.record_span(
            "judge",
            duration_ms=judge_ms,
            status=judge_result["status"],
            attributes={
                "faithfulness": judge_result["faithfulness"],
                "total_claims": judge_result["total_claims"],
                "hallucination_count": judge_result["hallucination_count"],
            },
        )
    else:
        judge_ms = 0
        judge_result = {
            "status": "skipped",
            "faithfulness": None,
            "faithfulness_pct": None,
            "total_claims": 0,
            "supported_claims": 0,
            "hallucination_count": 0,
            "latency_ms": 0,
            "claims": [],
        }
        tracer.record_span("judge", duration_ms=0, status="skipped", attributes={"reason": "no_llm"})

    # 6. Eval metrics (never mutating deterministic_score)
    skill_eval = compute_skill_metrics(
        matched_skills,
        skills_to_review,
        expected.get("matched_skills") or [],
        expected.get("missing_skills") or [],
    )
    retrieval_eval = compute_retrieval_metrics(
        retrieved_sections,
        expected.get("relevant_sections") or [],
        k=3,
    )
    range_eval = check_score_in_range(deterministic_score, expected.get("score_range") or [0, 100])

    trace_payload = tracer.finish(
        status="ok",
        summary={
            "score": deterministic_score,
            "max_relevance": rel_stats["max_relevance"],
            "avg_relevance": rel_stats["avg_relevance"],
            "faithfulness": judge_result["faithfulness"],
        },
    )

    return {
        "id": case_id,
        "category": category,
        "jd_title": case.get("jd_title"),
        "repeat_index": repeat_index,
        "retrieved_sections": retrieved_sections,
        "retrieved_chunks": [
            {
                "chunk_index": h.chunk_index,
                "section": h.section,
                "char_length": len(h.content),
                "relevance": h.relevance,
            }
            for h in hits
        ],
        "relevances": relevances,
        "max_relevance": rel_stats["max_relevance"],
        "avg_relevance": rel_stats["avg_relevance"],
        "avg_top3_relevance": rel_stats["avg_top3_relevance"],
        "matched_skills": matched_skills,
        "skills_to_review": skills_to_review,
        "score": deterministic_score,
        "score_breakdown": score_breakdown,
        "jd_requirements_parsed": jd_reqs,
        "skill_sources_summary": {
            "profile": sum(1 for src in skill_sources.values() if src == "profile"),
            "chunk_scan": sum(1 for src in skill_sources.values() if src == "chunk_scan"),
            "parent": sum(1 for src in skill_sources.values() if src == "parent"),
        },
        "profile_is_stale": is_parser_stale(parser_version),
        "ui_avg_evidence_relevance": prod_match_eval["avg_evidence_relevance"],
        "ai_review_status": ai_review_status,
        "ai_review": ai_review_dict,
        "judge": judge_result,
        "metrics": {
            "skill": skill_eval,
            "retrieval": retrieval_eval,
            "score_range": range_eval,
        },
        "latency_ms": {
            "embed": embed_ms,
            "retrieve": retrieve_ms,
            "skill_diff": skill_diff_ms,
            "qwen": qwen_ms,
            "judge": judge_ms,
        },
        "embed_cache_hit": cache_hit,
        "trace": trace_payload,
    }


async def _run_judge_only(args: argparse.Namespace) -> int:
    """Re-run judge ONLY on saved ai_review outputs from an existing results JSON."""
    source_path: Path = args.judge_only
    if not source_path.exists():
        print(f"Results file not found: {source_path}", file=sys.stderr)
        return 2

    saved = json.loads(source_path.read_text(encoding="utf-8"))
    meta = saved.get("run_metadata") or {}
    resume_id_str = args.resume_id or meta.get("resume_id")
    user_id = args.user_id if args.user_id is not None else meta.get("user_id")
    if not resume_id_str or user_id is None:
        print("Could not determine resume_id / user_id from results JSON; pass --resume-id and --user-id.", file=sys.stderr)
        return 2

    cases_list, schema_errors, _ = validate_cases_file(args.cases)
    if schema_errors:
        print(f"Schema validation failed for {args.cases}: {schema_errors}", file=sys.stderr)
        return 2
    jd_by_id = {c["id"]: c["jd_text"] for c in cases_list}

    saved_cases = list(saved.get("cases") or [])
    if args.case_ids:
        requested = {item.strip() for item in args.case_ids.split(",") if item.strip()}
        saved_cases = [c for c in saved_cases if c.get("id") in requested]
        if not saved_cases:
            print(f"No saved cases matched --case-ids={args.case_ids!r}.", file=sys.stderr)
            return 2

    resume_uuid = UUID(str(resume_id_str))
    settings = get_settings()
    updated_cases: list[dict[str, Any]] = []

    try:
        async with AsyncSessionLocal() as session:
            profile_json, parser_version, profile_version = await _load_latest_profile(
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
    redacted_profile = _compact_redacted_profile(profile_json)

    total_judge_calls = 0
    for idx, case_entry in enumerate(saved_cases):
        case_id = case_entry["id"]
        jd_text = jd_by_id.get(case_id, "")
        ai_review = case_entry.get("ai_review")

        # Reconstruct exact top-6 500-char passages Qwen saw using saved chunk_index ordering.
        passages: list[dict[str, str]] = []
        for ch in (case_entry.get("retrieved_chunks") or [])[:6]:
            cidx = ch.get("chunk_index")
            if cidx in chunks_by_index:
                sec, full_text = chunks_by_index[cidx]
                passages.append({"section": sec, "text": full_text[:500]})

        if idx > 0 and ai_review is not None and args.llm_delay > 0:
            await asyncio.sleep(args.llm_delay)

        logger.info("Judge-only | case=%s passages=%d jd_chars=%d", case_id, len(passages), len(jd_text))
        judge_result = await judge_ai_review(
            settings,
            redacted_profile,
            passages,
            ai_review,
            job_description=jd_text[:12000],
            batch_size=args.judge_batch_size,
            max_retries=args.llm_retries,
            base_backoff_seconds=max(args.llm_delay, 5.0),
            inter_batch_delay=args.llm_delay,
        )
        total_judge_calls += int(judge_result.get("llm_calls") or 0)

        new_entry = dict(case_entry)
        new_entry["previous_judge"] = {
            "prompt_version": (case_entry.get("judge") or {}).get("prompt_version"),
            "status": (case_entry.get("judge") or {}).get("status"),
            "faithfulness_pct": (case_entry.get("judge") or {}).get("faithfulness_pct"),
        }
        new_entry["judge"] = judge_result
        lat = dict(case_entry.get("latency_ms") or {})
        lat["judge"] = judge_result.get("latency_ms", 0)
        new_entry["latency_ms"] = lat
        updated_cases.append(new_entry)

    print(format_split_faithfulness_table(updated_cases))
    print(f"\nJudge-only LLM calls made: {total_judge_calls} (0 Qwen generator calls, 0 Jina calls)")

    payload = {
        "run_metadata": {
            **meta,
            "mode": "judge_only",
            "source_results_file": str(source_path),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "profile_version": profile_version,
            "parser_version": parser_version,
            "judge_only_llm_calls": total_judge_calls,
            "judge_has_job_description": True,
        },
        "summary": summarize_results(updated_cases),
        "cases": updated_cases,
    }
    out_path = save_results_json(payload, args.output_dir, suffix="_judge_only")
    print(f"Saved judge-only results to: {out_path}")
    return 0


async def _run_eval(args: argparse.Namespace) -> int:
    if args.judge_only is not None:
        return await _run_judge_only(args)
    cases, schema_errors, todo_warnings = validate_cases_file(args.cases)
    if args.dry_run:
        print(f"=== Dry-Run Schema Validation: {args.cases} ===")
        print(f"Cases found     : {len(cases)}")
        counts = {
            cat: sum(1 for c in cases if isinstance(c, dict) and c.get("category") == cat)
            for cat in ("strong", "partial", "weak")
        }
        print(f"Category counts : {counts}")
        print(f"Schema errors   : {len(schema_errors)}")
        for err in schema_errors:
            print(f"  ERROR: {err}")
        print(f"TODO warnings   : {len(todo_warnings)}")
        for warn in todo_warnings[:20]:
            print(f"  TODO : {warn}")
        if len(todo_warnings) > 20:
            print(f"  ... and {len(todo_warnings) - 20} more TODO placeholder(s)")
        return 1 if schema_errors else 0

    if schema_errors:
        print("Schema validation failed:", file=sys.stderr)
        for err in schema_errors:
            print(f"  ERROR: {err}", file=sys.stderr)
        return 2
    if todo_warnings:
        print(
            f"Refusing to run eval: {len(todo_warnings)} TODO placeholder(s) remain in {args.cases}. "
            "Fill in jd_title, jd_text, and expected labels first (or pass --dry-run to validate schema).",
            file=sys.stderr,
        )
        return 2

    if not args.resume_id or args.user_id is None:
        print("--resume-id and --user-id are required unless --dry-run is set.", file=sys.stderr)
        return 2
    if args.repeat < 1:
        print("--repeat must be >= 1.", file=sys.stderr)
        return 2

    if args.case_ids:
        requested = {item.strip() for item in args.case_ids.split(",") if item.strip()}
        cases = [c for c in cases if c["id"] in requested]
        if not cases:
            print(f"No cases matched --case-ids={args.case_ids!r}.", file=sys.stderr)
            return 2

    resume_uuid = UUID(args.resume_id)
    settings = get_settings()
    prompt_version = compute_prompt_version()

    all_runs: list[dict[str, Any]] = []
    runs_by_case: dict[str, list[dict[str, Any]]] = {}

    try:
        async with AsyncSessionLocal() as session:
            profile_json, parser_version, profile_version = await _load_latest_profile(
                session, args.user_id, resume_uuid
            )
            all_chunk_rows = (
                await session.execute(
                    select(ResumeEmbedding.content).where(ResumeEmbedding.resume_id == resume_uuid)
                )
            ).all()
            all_chunk_texts = [str(row[0]) for row in all_chunk_rows if row[0]]
            for repeat_idx in range(args.repeat):
                for case in cases:
                    result = await _eval_single_case(
                        session=session,
                        settings=settings,
                        case=case,
                        owner_user_id=args.user_id,
                        resume_id=resume_uuid,
                        profile_json=profile_json,
                        all_chunk_texts=all_chunk_texts,
                        parser_version=parser_version,
                        prompt_version=prompt_version,
                        top_k=args.top_k,
                        no_llm=args.no_llm,
                        cache_dir=args.cache_dir,
                        repeat_index=repeat_idx,
                        llm_delay=args.llm_delay,
                        llm_retries=args.llm_retries,
                        use_cache=not args.no_cache,
                        judge_batch_size=args.judge_batch_size,
                    )
                    all_runs.append(result)
                    runs_by_case.setdefault(case["id"], []).append(result)
    finally:
        await engine.dispose()

    # Primary table uses first repeat per case for clean aggregation; stability covers all repeats.
    primary_results = [runs_by_case[case["id"]][0] for case in cases]
    summary = summarize_results(primary_results)
    stability = None
    if args.repeat > 1:
        stability = [
            {"id": case["id"], **compute_stability_metrics(runs_by_case[case["id"]])}
            for case in cases
        ]

    print(format_report(primary_results, summary, stability=stability))

    payload = {
        "run_metadata": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "cases_file": str(args.cases),
            "resume_id": str(resume_uuid),
            "user_id": args.user_id,
            "profile_version": profile_version,
            "parser_version": parser_version,
            "chunking_version": CHUNKING_VERSION,
            "prompt_version": prompt_version,
            "embedding_model": settings.jina_embedding_model,
            "embedding_dimensions": settings.jina_embedding_dimensions,
            "llm_model": settings.llm_model,
            "top_k": args.top_k,
            "no_llm": args.no_llm,
            "repeat": args.repeat,
            "execution_mode": "direct_service_stages_no_http",
            "why_not_match_method": (
                "ResumeRetrievalService.match() always calls Qwen when resume_id is set, "
                "has no JD embedding cache hook, and does not expose per-stage latency_ms."
            ),
        },
        "summary": summary,
        "stability": stability,
        "cases": primary_results,
        "all_runs": all_runs if args.repeat > 1 else None,
    }
    out_path = save_results_json(payload, args.output_dir)
    print(f"\nSaved full results to: {out_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase 0 offline eval runner for Resume RAG + JD Compare.")
    parser.add_argument("--cases", type=Path, default=Path("evals/cases.yaml"), help="Path to YAML eval cases.")
    parser.add_argument("--resume-id", type=str, default=None, help="Target resume UUID.")
    parser.add_argument("--user-id", type=int, default=None, help="Owner Django user ID.")
    parser.add_argument("--top-k", type=int, default=8, help="Chunks to retrieve per JD (default: 8).")
    parser.add_argument("--no-llm", action="store_true", help="Skip Qwen ai_review and judge to save quota.")
    parser.add_argument("--repeat", type=int, default=1, help="Repeat each case N times for stability check.")
    parser.add_argument("--case-ids", type=str, default=None, help="Comma-separated case IDs subset to run.")
    parser.add_argument("--llm-delay", type=float, default=3.0, help="Seconds to sleep before each LLM call (default: 3.0).")
    parser.add_argument("--llm-retries", type=int, default=2, help="Max backoff retries on LLM HTTP 429/failure (default: 2).")
    parser.add_argument(
        "--judge-only",
        type=Path,
        default=None,
        help="Re-run judge ONLY on saved ai_review outputs from an existing results JSON (0 generator calls).",
    )
    parser.add_argument(
        "--judge-batch-size",
        type=int,
        default=4,
        help="Claims per judge LLM call (default: 4 to prevent JSON truncation).",
    )
    parser.add_argument("--no-cache", action="store_true", help="Bypass JD embedding disk cache and call Jina fresh.")
    parser.add_argument("--dry-run", action="store_true", help="Validate cases.yaml schema only (no DB/API calls).")
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=Path("evals/results/.embed_cache"),
        help="Disk cache directory for JD embeddings.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("evals/results"),
        help="Directory for timestamped JSON eval reports.",
    )
    return parser


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    args = build_parser().parse_args()
    return asyncio.run(_run_eval(args))


if __name__ == "__main__":
    raise SystemExit(main())
