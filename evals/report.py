"""Console reporting and JSON persistence for Phase 0 evaluation runs."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Sequence


def _fmt(value: Any, fmt: str = ".2f", suffix: str = "") -> str:
    if value is None:
        return "-"
    try:
        return f"{float(value):{fmt}}{suffix}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    sep = "-+-".join("-" * w for w in widths)
    lines = [" | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)), sep]
    for row in rows:
        lines.append(" | ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def format_report(
    case_results: Sequence[dict[str, Any]],
    summary: dict[str, Any],
    *,
    stability: Sequence[dict[str, Any]] | None = None,
) -> str:
    """Format per-case table, category summary, calibration, and threshold gates."""
    headers = [
        "id",
        "cat",
        "score",
        "expected",
        "skill P/R",
        "R@3",
        "P@3",
        "max_rel",
        "avg_t3",
        "stay%",
        "upd%",
        "miss%",
        "j_err",
        "lat_ms",
    ]
    rows: list[list[str]] = []
    for item in case_results:
        score_range = item.get("metrics", {}).get("score_range", {})
        lo = score_range.get("min")
        hi = score_range.get("max")
        passed_str = "PASS" if score_range.get("passed") else "FAIL"
        expected_col = (
            f"[{int(lo)}-{int(hi)}] {passed_str}"
            if lo is not None and hi is not None
            else "-"
        )
        skill = item.get("metrics", {}).get("skill", {})
        skill_col = f"{_fmt(skill.get('precision'))}/{_fmt(skill.get('recall'))}"
        retrieval = item.get("metrics", {}).get("retrieval", {})
        judge = item.get("judge") or {}
        by_type = judge.get("by_type") or {}
        j_err = int(judge.get("judge_error_count") or judge.get("error_claims") or 0)
        latency_total = sum(int(v or 0) for v in (item.get("latency_ms") or {}).values())
        rows.append(
            [
                str(item.get("id", ""))[:24],
                str(item.get("category", "")),
                _fmt(item.get("score"), ".1f"),
                expected_col,
                skill_col,
                _fmt(retrieval.get("recall_at_k")),
                _fmt(retrieval.get("precision_at_k")),
                _fmt(item.get("max_relevance"), ".3f"),
                _fmt(item.get("avg_top3_relevance"), ".3f"),
                _fmt((by_type.get("good_to_stay") or {}).get("faithfulness_pct"), ".1f", "%"),
                _fmt((by_type.get("suggested_updates") or {}).get("faithfulness_pct"), ".1f", "%"),
                _fmt((by_type.get("missing_requirements") or {}).get("faithfulness_pct"), ".1f", "%"),
                str(j_err) if by_type else "-",
                str(latency_total),
            ]
        )

    sections: list[str] = ["=== Per-Case Evaluation Results ===", _fmt_table(headers, rows)]

    cat_headers = [
        "category",
        "n",
        "avg_score",
        "skill_P",
        "skill_R",
        "R@3",
        "P@3",
        "MRR",
        "max_rel",
        "avg_rel",
        "avg_t3",
        "stay%",
        "upd%",
        "miss%",
        "j_err",
    ]
    cat_rows: list[list[str]] = []
    for label, stats in [
        ("strong", summary["by_category"]["strong"]),
        ("partial", summary["by_category"]["partial"]),
        ("weak", summary["by_category"]["weak"]),
        ("OVERALL", summary["overall"]),
    ]:
        st_pct = round(stats["stay_faithfulness"] * 100, 1) if stats.get("stay_faithfulness") is not None else None
        up_pct = round(stats["updates_faithfulness"] * 100, 1) if stats.get("updates_faithfulness") is not None else None
        mi_pct = round(stats["missing_faithfulness"] * 100, 1) if stats.get("missing_faithfulness") is not None else None
        cat_rows.append(
            [
                label,
                str(stats.get("count", 0)),
                _fmt(stats.get("avg_score"), ".1f"),
                _fmt(stats.get("skill_precision")),
                _fmt(stats.get("skill_recall")),
                _fmt(stats.get("recall_at_3")),
                _fmt(stats.get("precision_at_3")),
                _fmt(stats.get("mrr")),
                _fmt(stats.get("max_relevance"), ".3f"),
                _fmt(stats.get("avg_relevance"), ".3f"),
                _fmt(stats.get("avg_top3_relevance"), ".3f"),
                _fmt(st_pct, ".1f", "%"),
                _fmt(up_pct, ".1f", "%"),
                _fmt(mi_pct, ".1f", "%"),
                str(stats.get("judge_error_count", 0)),
            ]
        )
    sections.append("\n=== Summary by Category ===")
    sections.append(_fmt_table(cat_headers, cat_rows))

    cal = summary["calibration"]
    sections.append("\n=== Score Calibration ===")
    sections.append(
        f"avg_strong={_fmt(cal.get('avg_strong'), '.1f')} | "
        f"avg_partial={_fmt(cal.get('avg_partial'), '.1f')} | "
        f"avg_weak={_fmt(cal.get('avg_weak'), '.1f')} | "
        f"strong_weak_gap={_fmt(cal.get('strong_weak_gap'), '.1f')} | "
        f"inversions={len(cal.get('inversions') or [])}"
    )
    for inv in cal.get("inversions") or []:
        sections.append(
            f"  INVERSION: strong {inv['strong_id']} ({inv['strong_score']}) < "
            f"weak {inv['weak_id']} ({inv['weak_score']})"
        )

    th_headers = ["metric", "actual", "threshold", "status"]
    th_rows: list[list[str]] = []
    for name, check in summary["thresholds"].items():
        actual = check["actual"]
        threshold = check["threshold"]
        th_rows.append(
            [
                name,
                _fmt(actual, ".4f" if name != "strong_weak_gap" else ".2f"),
                f">= {threshold}",
                str(check["status"]).upper(),
            ]
        )
    sections.append("\n=== Threshold Gates ===")
    sections.append(_fmt_table(th_headers, th_rows))

    if stability:
        st_headers = ["id", "repeats", "score_range", "sec_order_same", "skills_same", "faith_std"]
        st_rows: list[list[str]] = []
        for s in stability:
            sp = s.get("score_spread") or {}
            score_rng = (
                f"{_fmt(sp.get('min'), '.1f')}..{_fmt(sp.get('max'), '.1f')}"
                if sp.get("min") is not None
                else "-"
            )
            st_rows.append(
                [
                    str(s.get("id", ""))[:24],
                    str(s.get("repeats", 0)),
                    score_rng,
                    "YES" if s.get("section_order_identical") else "NO",
                    "YES" if s.get("skill_diff_identical") else "NO",
                    _fmt((s.get("faithfulness_spread") or {}).get("std"), ".4f"),
                ]
            )
        sections.append("\n=== Repeat Stability ===")
        sections.append(_fmt_table(st_headers, st_rows))

    return "\n".join(sections)


def format_split_faithfulness_table(case_results: Sequence[dict[str, Any]]) -> str:
    """Format a dedicated split faithfulness report by claim type (no combined faith%)."""
    headers = ["case_id", "status", "j_err", "stay", "upd_ok", "upd_cur", "upd_inv!", "miss", "miss_jd", "miss_abs"]
    rows: list[list[str]] = []
    totals = {
        "j_err": 0,
        "stay_ok": 0, "stay_eval": 0,
        "upd_ok": 0, "upd_eval": 0, "upd_cur": 0, "upd_inv": 0,
        "miss_ok": 0, "miss_eval": 0, "miss_jd": 0, "miss_abs": 0,
    }
    for item in case_results:
        j = item.get("judge") or {}
        bt = j.get("by_type") or {}
        st = bt.get("good_to_stay") or {}
        up = bt.get("suggested_updates") or {}
        mi = bt.get("missing_requirements") or {}
        j_err = int(j.get("judge_error_count") or j.get("error_claims") or 0)
        st_eval = int(st.get("evaluated") if st.get("evaluated") is not None else (st.get("total") or 0))
        up_eval = int(up.get("evaluated") if up.get("evaluated") is not None else (up.get("total") or 0))
        mi_eval = int(mi.get("evaluated") if mi.get("evaluated") is not None else (mi.get("total") or 0))
        totals["j_err"] += j_err
        totals["stay_ok"] += int(st.get("supported") or 0)
        totals["stay_eval"] += st_eval
        totals["upd_ok"] += int(up.get("supported") or 0)
        totals["upd_eval"] += up_eval
        totals["upd_cur"] += int(up.get("current_text_supported") or 0)
        totals["upd_inv"] += int(up.get("invented_without_confirmation") or 0)
        totals["miss_ok"] += int(mi.get("supported") or 0)
        totals["miss_eval"] += mi_eval
        totals["miss_jd"] += int(mi.get("in_jd") or 0)
        totals["miss_abs"] += int(mi.get("absent_in_profile_skills") or 0)

        def _frac(ok: int | None, n: int | None) -> str:
            if not n:
                return "-"
            pct = round((ok or 0) / n * 100, 1)
            return f"{ok or 0}/{n} ({pct}%)"

        rows.append(
            [
                str(item.get("id", ""))[:28],
                str(j.get("status", "-")),
                str(j_err),
                _frac(st.get("supported"), st_eval),
                _frac(up.get("supported"), up_eval),
                _frac(up.get("current_text_supported"), up_eval),
                str(up.get("invented_without_confirmation", 0)),
                _frac(mi.get("supported"), mi_eval),
                _frac(mi.get("in_jd"), mi_eval),
                _frac(mi.get("absent_in_profile_skills"), mi_eval),
            ]
        )

    def _tot(ok: int, n: int) -> str:
        return f"{ok}/{n} ({round(ok / n * 100, 1)}%)" if n else "-"

    rows.append(
        [
            "TOTAL",
            "-",
            str(totals["j_err"]),
            _tot(totals["stay_ok"], totals["stay_eval"]),
            _tot(totals["upd_ok"], totals["upd_eval"]),
            _tot(totals["upd_cur"], totals["upd_eval"]),
            str(totals["upd_inv"]),
            _tot(totals["miss_ok"], totals["miss_eval"]),
            _tot(totals["miss_jd"], totals["miss_eval"]),
            _tot(totals["miss_abs"], totals["miss_eval"]),
        ]
    )
    return "=== Split Faithfulness by Claim Type ===\n" + _fmt_table(headers, rows)


def save_results_json(payload: dict[str, Any], output_dir: Path, *, suffix: str = "") -> Path:
    """Write full evaluation run JSON to evals/results/<timestamp>.json."""
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = output_dir / f"{timestamp}{suffix}.json"
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path
