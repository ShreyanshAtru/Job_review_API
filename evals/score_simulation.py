"""Offline Score v2 simulation (zero LLM, zero Jina, zero DB calls).

Loads a saved eval results JSON (matched_skills, skills_to_review, max_relevance)
plus manual importance annotations in evals/cases.yaml, and compares:

  A) Current deterministic score: matched / (matched + missing) * 100
  B) Weighted score:
       - mandatory skill weight = 1.0
       - preferred skill weight = 0.3
       - OR group counts as 1 unit (matched if ANY member is matched).
         Group weight = 0.3 if all members are marked preferred, else 1.0.
       - Any detected JD skill not explicitly annotated defaults to mandatory (1.0).
  C) B + core skill penalty:
       - For each missing skill in expected.core_skills, multiply B by 0.7
         (capped at min 0).
  D) C + vector hybrid:
       - 0.85 * C + 0.15 * normalized_max_relevance * 100
       - Uses min-max normalization over observed dataset max_relevance:
         (max_rel - min_obs) / (max_obs - min_obs) clamped to [0, 1].
         Also prints the full distribution so scaling assumptions stay transparent.

Usage:
  venv/bin/python -m evals.score_simulation
  venv/bin/python -m evals.score_simulation --results evals/results/20261231T075717Z_judge_only.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean, pstdev
from typing import Any

import yaml

DEFAULT_RESULTS = Path("evals/results/20261231T075717Z_judge_only.json")
DEFAULT_CASES = Path("evals/cases.yaml")

MANDATORY_WEIGHT = 1.0
PREFERRED_WEIGHT = 0.3
CORE_PENALTY_FACTOR = 0.7
HYBRID_SKILL_WEIGHT = 0.85
HYBRID_VECTOR_WEIGHT = 0.15


def _norm(skill: str) -> str:
    return " ".join(str(skill).strip().casefold().split())


def score_b_weighted(
    matched_skills: list[str],
    missing_skills: list[str],
    skill_importance: dict[str, Any],
) -> tuple[float, dict[str, Any]]:
    """Compute weighted score B with mandatory=1.0, preferred=0.3, OR-group=1 unit."""
    matched_set = {_norm(s) for s in matched_skills}
    missing_set = {_norm(s) for s in missing_skills}
    detected_set = matched_set | missing_set

    preferred_set = {_norm(s) for s in (skill_importance.get("preferred") or [])}
    or_groups: list[list[str]] = list(skill_importance.get("or_groups") or [])

    consumed: set[str] = set()
    earned = 0.0
    possible = 0.0

    mand_matched = mand_total = 0
    pref_matched = pref_total = 0
    or_matched = or_total = 0

    # 1. Process OR groups first (only if at least one member was detected in the JD).
    for group in or_groups:
        gnorm = [_norm(s) for s in group if str(s).strip()]
        present_in_jd = [s for s in gnorm if s in detected_set]
        if not present_in_jd:
            continue
        consumed.update(present_in_jd)
        is_pref_group = all(s in preferred_set for s in present_in_jd)
        weight = PREFERRED_WEIGHT if is_pref_group else MANDATORY_WEIGHT
        hit = any(s in matched_set for s in present_in_jd)
        possible += weight
        if hit:
            earned += weight
        or_total += 1
        if hit:
            or_matched += 1
        if is_pref_group:
            pref_total += 1
            if hit:
                pref_matched += 1
        else:
            mand_total += 1
            if hit:
                mand_matched += 1

    # 2. Remaining individual detected JD skills (unannotated default to mandatory=1.0).
    for skill in sorted(detected_set - consumed):
        is_pref = skill in preferred_set
        weight = PREFERRED_WEIGHT if is_pref else MANDATORY_WEIGHT
        hit = skill in matched_set
        possible += weight
        if hit:
            earned += weight
        if is_pref:
            pref_total += 1
            if hit:
                pref_matched += 1
        else:
            mand_total += 1
            if hit:
                mand_matched += 1

    score = round((earned / possible) * 100, 1) if possible > 0 else 0.0
    return score, {
        "earned": round(earned, 2),
        "possible": round(possible, 2),
        "mandatory": f"{mand_matched}/{mand_total}",
        "preferred": f"{pref_matched}/{pref_total}",
        "or_groups": f"{or_matched}/{or_total}",
    }


def score_c_core_penalty(
    score_b: float,
    missing_skills: list[str],
    core_skills: list[str],
) -> tuple[float, list[str]]:
    """Multiply score B by 0.7 for each missing core skill (min 0)."""
    missing_set = {_norm(s) for s in missing_skills}
    missing_core = [s for s in core_skills if _norm(s) in missing_set]
    score = max(0.0, score_b * (CORE_PENALTY_FACTOR ** len(missing_core)))
    return round(score, 1), missing_core


def _fmt_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    sep = "-+-".join("-" * w for w in widths)
    lines = [" | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)), sep]
    for row in rows:
        lines.append(" | ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _evaluate_gates(records: list[dict[str, Any]], key: str) -> dict[str, Any]:
    strong = [r for r in records if r["category"] == "strong"]
    partial = [r for r in records if r["category"] == "partial"]
    weak = [r for r in records if r["category"] == "weak"]

    avg_s = round(mean(r[key] for r in strong), 1)
    avg_p = round(mean(r[key] for r in partial), 1)
    avg_w = round(mean(r[key] for r in weak), 1)
    sp_gap = round(avg_s - avg_p, 1)
    sw_gap = round(avg_s - avg_w, 1)

    lowest_strong = min(strong, key=lambda r: r[key])
    max_partial_over = max(
        (r[key] - lowest_strong[key] for r in partial),
        default=0.0,
    )
    offending_partials = [
        (r["id"], r[key], round(r[key] - lowest_strong[key], 1))
        for r in partial
        if r[key] - lowest_strong[key] > 5.0
    ]

    checks = {
        "strong_avg_ge_75": avg_s >= 75.0,
        "partial_avg_40_65": 40.0 <= avg_p <= 65.0,
        "weak_avg_le_40": avg_w <= 40.0,
        "strong_partial_gap_ge_15": sp_gap >= 15.0,
        "no_partial_gt_5_above_min_strong": not offending_partials,
    }
    return {
        "avg_strong": avg_s,
        "avg_partial": avg_p,
        "avg_weak": avg_w,
        "strong_partial_gap": sp_gap,
        "strong_weak_gap": sw_gap,
        "lowest_strong": (lowest_strong["id"], lowest_strong[key]),
        "max_partial_over_min_strong": round(max_partial_over, 1),
        "offending_partials": offending_partials,
        "checks": checks,
        "all_passed": all(checks.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline Score v2 simulation (A/B/C/D).")
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    args = parser.parse_args()

    results = json.loads(args.results.read_text(encoding="utf-8"))
    cases_raw = yaml.safe_load(args.cases.read_text(encoding="utf-8"))["cases"]
    cases_by_id = {c["id"]: c for c in cases_raw}

    rels = [float(r["max_relevance"]) for r in results["cases"] if r.get("max_relevance") is not None]
    rel_min, rel_max = min(rels), max(rels)
    rel_mean, rel_std = mean(rels), pstdev(rels)
    print(f"=== max_relevance Distribution ({len(rels)} cases) ===")
    print(
        f"min={rel_min:.4f} | max={rel_max:.4f} | range={rel_max - rel_min:.4f} | "
        f"mean={rel_mean:.4f} | std={rel_std:.4f}"
    )
    print(
        f"D normalization formula: norm = (max_rel - {rel_min:.4f}) / ({rel_max:.4f} - {rel_min:.4f}) clamped to [0, 1]; "
        f"D = {HYBRID_SKILL_WEIGHT} * C + {HYBRID_VECTOR_WEIGHT} * (norm * 100)\n"
    )

    records: list[dict[str, Any]] = []
    for r in results["cases"]:
        cid = r["id"]
        c = cases_by_id[cid]
        expected = c["expected"]
        lo, hi = expected["score_range"]
        matched = r.get("matched_skills") or []
        missing = r.get("skills_to_review") or []
        max_rel = float(r["max_relevance"])

        score_a = float(r["score"])
        score_b, b_detail = score_b_weighted(matched, missing, expected.get("skill_importance") or {})
        score_c, missing_core = score_c_core_penalty(score_b, missing, expected.get("core_skills") or [])
        norm_rel = (max_rel - rel_min) / (rel_max - rel_min) if rel_max > rel_min else 0.5
        norm_rel = max(0.0, min(1.0, norm_rel))
        score_d = round(HYBRID_SKILL_WEIGHT * score_c + HYBRID_VECTOR_WEIGHT * (norm_rel * 100.0), 1)

        records.append(
            {
                "id": cid,
                "category": r["category"],
                "expected_range": (lo, hi),
                "max_rel": max_rel,
                "norm_rel": round(norm_rel, 3),
                "A": score_a,
                "B": score_b,
                "C": score_c,
                "D": score_d,
                "b_detail": b_detail,
                "missing_core": missing_core,
            }
        )

    headers = ["case_id", "cat", "exp", "A", "B", "C", "D", "mand", "pref", "or", "miss_core", "B_ok", "C_ok"]
    rows: list[list[str]] = []
    for rec in records:
        lo, hi = rec["expected_range"]
        rows.append(
            [
                rec["id"][:26],
                rec["category"],
                f"[{lo}-{hi}]",
                f"{rec['A']:.1f}",
                f"{rec['B']:.1f}",
                f"{rec['C']:.1f}",
                f"{rec['D']:.1f}",
                rec["b_detail"]["mandatory"],
                rec["b_detail"]["preferred"],
                rec["b_detail"]["or_groups"],
                ",".join(rec["missing_core"]) or "-",
                "PASS" if lo <= rec["B"] <= hi else "FAIL",
                "PASS" if lo <= rec["C"] <= hi else "FAIL",
            ]
        )
    print("=== Per-Case Simulation (A=Current, B=Weighted+OR, C=B+CorePenalty, D=C+VectorHybrid) ===")
    print(_fmt_table(headers, rows))

    sum_headers = ["formula", "strong", "partial", "weak", "S-P", "S-W", "min_S", "max_P_over", "gates"]
    sum_rows: list[list[str]] = []
    print("\n=== Category Averages & Gate Checks ===")
    for key in ("A", "B", "C", "D"):
        g = _evaluate_gates(records, key)
        passed_n = sum(1 for v in g["checks"].values() if v)
        sum_rows.append(
            [
                key,
                f"{g['avg_strong']:.1f}",
                f"{g['avg_partial']:.1f}",
                f"{g['avg_weak']:.1f}",
                f"{g['strong_partial_gap']:.1f}",
                f"{g['strong_weak_gap']:.1f}",
                f"{g['lowest_strong'][1]:.1f}",
                f"{g['max_partial_over_min_strong']:+.1f}",
                f"{passed_n}/5 {'PASS' if g['all_passed'] else 'FAIL'}",
            ]
        )
    print(_fmt_table(sum_headers, sum_rows))

    print("\n=== Detailed Gate Status ===")
    for key in ("A", "B", "C", "D"):
        g = _evaluate_gates(records, key)
        print(f"Formula {key}: {g['checks']}")
        if g["offending_partials"]:
            print(f"  Partials >5 pts above lowest strong ({g['lowest_strong']}): {g['offending_partials']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
