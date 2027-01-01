"""Online evaluation report aggregator over match_events (no raw JD/resume text)."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from talent_api.persistence.models import MatchEvent

KNOWN_FLAGS = ("evidence_dropped", "invention_forced", "missing_invalid", "jd_parse_failed")


async def build_eval_report(session: AsyncSession, days: int = 7) -> dict[str, Any]:
    """Compute online eval telemetry over the last `days` days."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (
        await session.execute(
            select(MatchEvent).where(MatchEvent.created_at >= cutoff).order_by(MatchEvent.created_at.desc())
        )
    ).scalars().all()

    total = len(rows)
    if total == 0:
        return {
            "days": days,
            "total_events": 0,
            "score_distribution": {"0-20": 0, "20-40": 0, "40-60": 0, "60-80": 0, "80-100": 0, "null": 0},
            "score_stats": {"min": None, "mean": None, "max": None},
            "jd_parse_failures": 0,
            "jd_parse_failure_pct": 0.0,
            "guardrail_flags": {flag: {"count": 0, "pct": 0.0} for flag in KNOWN_FLAGS},
            "top_missing_mandatory": [],
            "llm_attempted": 0,
            "llm_failed": 0,
            "llm_error_rate_pct": 0.0,
            "avg_max_relevance": None,
            "avg_avg_relevance": None,
            "feedback": {
                "total_rated": 0,
                "rating": {"up": 0, "down": 0},
                "score_feel": {"too_high": 0, "about_right": 0, "too_low": 0},
            },
        }

    buckets = {"0-20": 0, "20-40": 0, "40-60": 0, "60-80": 0, "80-100": 0, "null": 0}
    scores: list[float] = []
    max_rels: list[float] = []
    avg_rels: list[float] = []
    flag_counts: Counter[str] = Counter()
    missing_counter: Counter[str] = Counter()
    jd_failures = 0
    llm_attempted = 0
    llm_failed = 0
    rating_counts = {"up": 0, "down": 0}
    feel_counts = {"too_high": 0, "about_right": 0, "too_low": 0}
    total_rated = 0

    for ev in rows:
        if ev.score is None:
            buckets["null"] += 1
        else:
            s = float(ev.score)
            scores.append(s)
            if s < 20:
                buckets["0-20"] += 1
            elif s < 40:
                buckets["20-40"] += 1
            elif s < 60:
                buckets["40-60"] += 1
            elif s < 80:
                buckets["60-80"] += 1
            else:
                buckets["80-100"] += 1

        if ev.max_relevance is not None:
            max_rels.append(float(ev.max_relevance))
        if ev.avg_relevance is not None:
            avg_rels.append(float(ev.avg_relevance))
        if ev.jd_parse_failed:
            jd_failures += 1
        for flag in (ev.guardrail_flags or []):
            flag_counts[str(flag)] += 1
        for skill in (ev.missing_mandatory_skills or []):
            missing_counter[str(skill)] += 1
        if ev.ai_review_status in {"ok", "failed"}:
            llm_attempted += 1
            if ev.ai_review_status == "failed":
                llm_failed += 1
        if ev.feedback_rating in rating_counts or ev.feedback_score_feel in feel_counts:
            total_rated += 1
            if ev.feedback_rating in rating_counts:
                rating_counts[ev.feedback_rating] += 1
            if ev.feedback_score_feel in feel_counts:
                feel_counts[ev.feedback_score_feel] += 1

    all_flags = list(KNOWN_FLAGS) + sorted(f for f in flag_counts if f not in KNOWN_FLAGS)
    return {
        "days": days,
        "total_events": total,
        "score_distribution": buckets,
        "score_stats": {
            "min": round(min(scores), 1) if scores else None,
            "mean": round(sum(scores) / len(scores), 1) if scores else None,
            "max": round(max(scores), 1) if scores else None,
        },
        "jd_parse_failures": jd_failures,
        "jd_parse_failure_pct": round((jd_failures / total) * 100, 1),
        "guardrail_flags": {
            flag: {
                "count": flag_counts[flag],
                "pct": round((flag_counts[flag] / total) * 100, 1),
            }
            for flag in all_flags
        },
        "top_missing_mandatory": missing_counter.most_common(10),
        "llm_attempted": llm_attempted,
        "llm_failed": llm_failed,
        "llm_error_rate_pct": round((llm_failed / llm_attempted) * 100, 1) if llm_attempted else 0.0,
        "avg_max_relevance": round(sum(max_rels) / len(max_rels), 4) if max_rels else None,
        "avg_avg_relevance": round(sum(avg_rels) / len(avg_rels), 4) if avg_rels else None,
        "feedback": {
            "total_rated": total_rated,
            "rating": rating_counts,
            "score_feel": feel_counts,
        },
    }


def format_eval_report(report: dict[str, Any]) -> str:
    """Format report dict as a readable CLI summary."""
    lines = [
        f"=== Online Eval Report (last {report['days']} days) ===",
        f"Total MatchEvents    : {report['total_events']}",
    ]
    stats = report["score_stats"]
    dist = report["score_distribution"]
    lines.append(
        f"Score stats          : min={stats['min']} | mean={stats['mean']} | max={stats['max']}"
    )
    lines.append(
        "Score distribution   : "
        + " | ".join(f"{k}={v}" for k, v in dist.items())
    )
    lines.append(
        f"JD parse failures    : {report['jd_parse_failures']}/{report['total_events']} "
        f"({report['jd_parse_failure_pct']}%)"
    )
    lines.append("Guardrail flag rates :")
    for flag, info in report["guardrail_flags"].items():
        lines.append(f"  - {flag:<20}: {info['count']} ({info['pct']}%)")
    lines.append(
        f"LLM error rate       : {report['llm_failed']}/{report['llm_attempted']} "
        f"({report['llm_error_rate_pct']}%)"
    )
    lines.append(
        f"Avg max_relevance    : {report['avg_max_relevance']} | avg_relevance={report['avg_avg_relevance']}"
    )
    fb = report["feedback"]
    lines.append(
        f"Feedback ({fb['total_rated']} rated) : "
        f"up={fb['rating']['up']} down={fb['rating']['down']} | "
        f"too_high={fb['score_feel']['too_high']} about_right={fb['score_feel']['about_right']} too_low={fb['score_feel']['too_low']}"
    )
    lines.append("Top missing mandatory skills:")
    if report["top_missing_mandatory"]:
        for skill, count in report["top_missing_mandatory"]:
            lines.append(f"  - {skill:<24}: {count}")
    else:
        lines.append("  (none)")
    return "\n".join(lines)
