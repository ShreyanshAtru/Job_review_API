"""Pure evaluation metrics for Phase 0 Resume RAG + JD Compare.

All functions in this module are pure (no I/O, no network, no DB) and can be
unit-tested directly with pytest.
"""

from __future__ import annotations

from statistics import pstdev
from typing import Any, Iterable, Sequence

THRESHOLDS: dict[str, float] = {
    "skill_precision": 0.85,
    "skill_recall": 0.80,
    "recall_at_3": 0.80,
    "precision_at_3": 0.60,
    "strong_weak_gap": 30.0,
    "stay_faithfulness": 0.90,
    "updates_faithfulness": 0.90,
    "missing_faithfulness": 0.90,
}

VALID_CATEGORIES = frozenset({"strong", "partial", "weak"})
VALID_SECTIONS = frozenset(
    {
        "general",
        "summary",
        "experience",
        "skills",
        "education",
        "projects",
        "certifications",
        "awards",
    }
)


def _norm_label(value: str) -> str:
    return " ".join(str(value).strip().casefold().split())


def _prf(predicted: set[Any], expected: set[Any]) -> dict[str, float | int]:
    """Compute precision, recall, and F1 between two label sets.

    When both sets are empty, returns precision=1.0, recall=1.0, f1=1.0.
    When only one set is empty, returns precision=0.0, recall=0.0, f1=0.0.
    """
    tp = len(predicted & expected)
    fp = len(predicted - expected)
    fn = len(expected - predicted)
    if not predicted and not expected:
        precision = recall = f1 = 1.0
    elif not predicted or not expected:
        precision = recall = f1 = 0.0
    else:
        precision = tp / (tp + fp)
        recall = tp / (tp + fn)
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def compute_skill_metrics(
    predicted_matched: Iterable[str],
    predicted_missing: Iterable[str],
    expected_matched: Iterable[str],
    expected_missing: Iterable[str],
) -> dict[str, Any]:
    """Compute skill diff precision, recall, and F1 vs expected matched + missing.

    Reports:
    - overall (top-level precision/recall/f1): exact label-aware micro scores over
      ``("matched", skill)`` and ``("missing", skill)`` tuples so swapping a
      matched skill into missing counts as both FP and FN.
    - matched: P/R/F1 for ``matched_skills`` only.
    - missing: P/R/F1 for ``skills_to_review`` (missing) only.
    """
    pred_m = {_norm_label(s) for s in predicted_matched if str(s).strip()}
    pred_x = {_norm_label(s) for s in predicted_missing if str(s).strip()}
    exp_m = {_norm_label(s) for s in expected_matched if str(s).strip()}
    exp_x = {_norm_label(s) for s in expected_missing if str(s).strip()}

    pred_labeled = {("matched", s) for s in pred_m} | {("missing", s) for s in pred_x}
    exp_labeled = {("matched", s) for s in exp_m} | {("missing", s) for s in exp_x}

    overall = _prf(pred_labeled, exp_labeled)
    matched = _prf(pred_m, exp_m)
    missing = _prf(pred_x, exp_x)

    return {
        "precision": overall["precision"],
        "recall": overall["recall"],
        "f1": overall["f1"],
        "tp": overall["tp"],
        "fp": overall["fp"],
        "fn": overall["fn"],
        "matched": matched,
        "missing": missing,
    }


def compute_retrieval_metrics(
    retrieved_sections: Sequence[str],
    expected_relevant_sections: Iterable[str],
    k: int = 3,
) -> dict[str, Any]:
    """Compute Recall@k, Precision@k, and MRR for retrieved section labels.

    - Recall@k: fraction of unique expected relevant sections found in the top-k
      retrieved chunks.
    - Precision@k: fraction of the top-k retrieved chunks (capped at len(retrieved))
      whose section is in ``expected_relevant_sections``.
    - MRR: 1 / (1-indexed rank of first relevant chunk), or 0.0 if none found.
    """
    expected = {_norm_label(s) for s in expected_relevant_sections if str(s).strip()}
    retrieved = [_norm_label(s) for s in retrieved_sections if str(s).strip()]

    if k <= 0:
        raise ValueError("k must be a positive integer.")

    top_k = retrieved[:k]
    if not expected:
        return {
            "k": k,
            "recall_at_k": 1.0 if not top_k else 0.0,
            "precision_at_k": 1.0 if not top_k else 0.0,
            "mrr": 0.0,
            "first_relevant_rank": None,
        }

    top_k_set = set(top_k)
    hits_unique = len(top_k_set & expected)
    recall_at_k = hits_unique / len(expected)

    relevant_in_top_k = sum(1 for section in top_k if section in expected)
    precision_at_k = relevant_in_top_k / len(top_k) if top_k else 0.0

    first_rank: int | None = None
    for idx, section in enumerate(retrieved, start=1):
        if section in expected:
            first_rank = idx
            break
    mrr = (1.0 / first_rank) if first_rank is not None else 0.0

    return {
        "k": k,
        "recall_at_k": round(recall_at_k, 4),
        "precision_at_k": round(precision_at_k, 4),
        "mrr": round(mrr, 4),
        "first_relevant_rank": first_rank,
    }


def compute_relevance_stats(relevances: Sequence[float]) -> dict[str, float | None]:
    """Compute max, average, and average top-3 chunk relevance."""
    values = [float(v) for v in relevances]
    if not values:
        return {
            "max_relevance": None,
            "avg_relevance": None,
            "avg_top3_relevance": None,
        }
    top3 = values[:3]
    return {
        "max_relevance": round(max(values), 4),
        "avg_relevance": round(sum(values) / len(values), 4),
        "avg_top3_relevance": round(sum(top3) / len(top3), 4),
    }


def check_score_in_range(
    score: float | None,
    score_range: Sequence[float],
) -> dict[str, Any]:
    """Return pass/fail for whether a deterministic score falls in [min, max]."""
    if len(score_range) != 2:
        raise ValueError("score_range must contain exactly [min, max].")
    lo, hi = float(score_range[0]), float(score_range[1])
    if lo > hi:
        raise ValueError("score_range min cannot exceed max.")
    if score is None:
        return {
            "passed": False,
            "score": None,
            "min": lo,
            "max": hi,
            "reason": "score_is_none",
        }
    val = float(score)
    passed = lo <= val <= hi
    return {
        "passed": passed,
        "score": round(val, 2),
        "min": lo,
        "max": hi,
        "reason": "ok" if passed else "out_of_range",
    }


def compute_calibration_metrics(case_results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Compute score calibration across strong/partial/weak categories.

    Detects any inversion where a strong case scores strictly below a weak case.
    Each item expects keys: ``id``, ``category``, ``score`` (float | None).
    """
    by_category: dict[str, list[dict[str, Any]]] = {"strong": [], "partial": [], "weak": []}
    for item in case_results:
        category = str(item.get("category") or "").strip().casefold()
        score = item.get("score")
        if category in by_category and score is not None:
            by_category[category].append({"id": item.get("id", "unknown"), "score": float(score)})

    def _avg(entries: list[dict[str, Any]]) -> float | None:
        if not entries:
            return None
        return round(sum(e["score"] for e in entries) / len(entries), 2)

    avg_strong = _avg(by_category["strong"])
    avg_partial = _avg(by_category["partial"])
    avg_weak = _avg(by_category["weak"])
    gap = (
        round(avg_strong - avg_weak, 2)
        if avg_strong is not None and avg_weak is not None
        else None
    )

    inversions: list[dict[str, Any]] = []
    for s in by_category["strong"]:
        for w in by_category["weak"]:
            if s["score"] < w["score"]:
                inversions.append(
                    {
                        "strong_id": s["id"],
                        "strong_score": s["score"],
                        "weak_id": w["id"],
                        "weak_score": w["score"],
                        "delta": round(s["score"] - w["score"], 2),
                    }
                )

    return {
        "avg_strong": avg_strong,
        "avg_partial": avg_partial,
        "avg_weak": avg_weak,
        "strong_weak_gap": gap,
        "has_inversion": bool(inversions),
        "inversions": inversions,
    }


def compute_stability_metrics(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Summarize repeatability across --repeat N runs of the same case."""
    if not runs:
        return {"repeats": 0}

    scores = [float(r["score"]) for r in runs if r.get("score") is not None]
    section_orders = [tuple(r.get("retrieved_sections") or []) for r in runs]
    skill_diffs = [
        (tuple(sorted(r.get("matched_skills") or [])), tuple(sorted(r.get("skills_to_review") or [])))
        for r in runs
    ]
    faithfulness_vals = [
        float(r["judge"]["faithfulness"])
        for r in runs
        if isinstance(r.get("judge"), dict) and r["judge"].get("faithfulness") is not None
    ]

    def _spread(values: list[float]) -> dict[str, float | None]:
        if not values:
            return {"min": None, "max": None, "mean": None, "std": None}
        return {
            "min": round(min(values), 4),
            "max": round(max(values), 4),
            "mean": round(sum(values) / len(values), 4),
            "std": round(pstdev(values), 4) if len(values) > 1 else 0.0,
        }

    return {
        "repeats": len(runs),
        "score_spread": _spread(scores),
        "section_order_identical": len(set(section_orders)) <= 1,
        "unique_section_orders": len(set(section_orders)),
        "skill_diff_identical": len(set(skill_diffs)) <= 1,
        "faithfulness_spread": _spread(faithfulness_vals),
    }


def summarize_results(case_results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate case-level eval outputs into category averages and threshold checks."""

    def _mean(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    def _collect(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
        scores = [float(r["score"]) for r in rows if r.get("score") is not None]
        skill_p = [
            float(r["metrics"]["skill"]["precision"])
            for r in rows
            if r.get("metrics", {}).get("skill", {}).get("precision") is not None
        ]
        skill_r = [
            float(r["metrics"]["skill"]["recall"])
            for r in rows
            if r.get("metrics", {}).get("skill", {}).get("recall") is not None
        ]
        skill_f1 = [
            float(r["metrics"]["skill"]["f1"])
            for r in rows
            if r.get("metrics", {}).get("skill", {}).get("f1") is not None
        ]
        r3 = [
            float(r["metrics"]["retrieval"]["recall_at_k"])
            for r in rows
            if r.get("metrics", {}).get("retrieval", {}).get("recall_at_k") is not None
        ]
        p3 = [
            float(r["metrics"]["retrieval"]["precision_at_k"])
            for r in rows
            if r.get("metrics", {}).get("retrieval", {}).get("precision_at_k") is not None
        ]
        mrr = [
            float(r["metrics"]["retrieval"]["mrr"])
            for r in rows
            if r.get("metrics", {}).get("retrieval", {}).get("mrr") is not None
        ]
        max_rel = [float(r["max_relevance"]) for r in rows if r.get("max_relevance") is not None]
        avg_rel = [float(r["avg_relevance"]) for r in rows if r.get("avg_relevance") is not None]
        avg_top3_rel = [
            float(r["avg_top3_relevance"]) for r in rows if r.get("avg_top3_relevance") is not None
        ]
        stay_ok = stay_eval = 0
        upd_ok = upd_eval = 0
        miss_ok = miss_eval = 0
        judge_err_total = 0
        for r in rows:
            j = r.get("judge")
            if not isinstance(j, dict):
                continue
            judge_err_total += int(j.get("judge_error_count") or j.get("error_claims") or 0)
            bt = j.get("by_type") or {}
            st = bt.get("good_to_stay") or {}
            up = bt.get("suggested_updates") or {}
            mi = bt.get("missing_requirements") or {}
            stay_ok += int(st.get("supported") or 0)
            stay_eval += int(st.get("evaluated") if st.get("evaluated") is not None else (st.get("total") or 0))
            upd_ok += int(up.get("supported") or 0)
            upd_eval += int(up.get("evaluated") if up.get("evaluated") is not None else (up.get("total") or 0))
            miss_ok += int(mi.get("supported") or 0)
            miss_eval += int(mi.get("evaluated") if mi.get("evaluated") is not None else (mi.get("total") or 0))
        stay_faith = round(stay_ok / stay_eval, 4) if stay_eval else None
        upd_faith = round(upd_ok / upd_eval, 4) if upd_eval else None
        miss_faith = round(miss_ok / miss_eval, 4) if miss_eval else None
        range_checks = [
            r["metrics"]["score_range"]["passed"]
            for r in rows
            if isinstance(r.get("metrics", {}).get("score_range"), dict)
        ]
        return {
            "count": len(rows),
            "avg_score": _mean(scores),
            "skill_precision": _mean(skill_p),
            "skill_recall": _mean(skill_r),
            "skill_f1": _mean(skill_f1),
            "recall_at_3": _mean(r3),
            "precision_at_3": _mean(p3),
            "mrr": _mean(mrr),
            "max_relevance": _mean(max_rel),
            "avg_relevance": _mean(avg_rel),
            "avg_top3_relevance": _mean(avg_top3_rel),
            "stay_faithfulness": stay_faith,
            "updates_faithfulness": upd_faith,
            "missing_faithfulness": miss_faith,
            "judge_error_count": judge_err_total,
            "score_range_passed": sum(1 for ok in range_checks if ok),
            "score_range_total": len(range_checks),
        }

    overall = _collect(case_results)
    by_category: dict[str, dict[str, Any]] = {}
    for category in ("strong", "partial", "weak"):
        subset = [r for r in case_results if str(r.get("category") or "").casefold() == category]
        by_category[category] = _collect(subset)

    calibration = compute_calibration_metrics(case_results)
    threshold_checks = evaluate_thresholds(overall, calibration)

    return {
        "overall": overall,
        "by_category": by_category,
        "calibration": calibration,
        "thresholds": threshold_checks,
    }


def evaluate_thresholds(
    overall: dict[str, Any],
    calibration: dict[str, Any],
    thresholds: dict[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    """Evaluate aggregate metrics against Phase 0 pass/fail thresholds."""
    limits = thresholds or THRESHOLDS
    values = {
        "skill_precision": overall.get("skill_precision"),
        "skill_recall": overall.get("skill_recall"),
        "recall_at_3": overall.get("recall_at_3"),
        "precision_at_3": overall.get("precision_at_3"),
        "strong_weak_gap": calibration.get("strong_weak_gap"),
        "stay_faithfulness": overall.get("stay_faithfulness"),
        "updates_faithfulness": overall.get("updates_faithfulness"),
        "missing_faithfulness": overall.get("missing_faithfulness"),
    }
    checks: dict[str, dict[str, Any]] = {}
    for name, threshold in limits.items():
        actual = values.get(name)
        if actual is None:
            status = "skipped"
            passed = None
        else:
            passed = float(actual) >= float(threshold)
            status = "pass" if passed else "fail"
        checks[name] = {
            "actual": actual,
            "threshold": threshold,
            "passed": passed,
            "status": status,
        }
    return checks
