from pathlib import Path

import pytest

from evals.judge import (
    judge_ai_review,
    parse_and_repair_json_object,
    verify_quote_fragments,
)
from evals.metrics import (
    check_score_in_range,
    compute_calibration_metrics,
    compute_relevance_stats,
    compute_retrieval_metrics,
    compute_skill_metrics,
    compute_stability_metrics,
    evaluate_thresholds,
    summarize_results,
)
from evals.run_eval import validate_cases_file
from evals.tracing import CHUNKING_VERSION, EvalTracer
from talent_api.core.config import get_settings


def test_skill_metrics_exact_match() -> None:
    res = compute_skill_metrics(
        predicted_matched=["Python", "FastAPI"],
        predicted_missing=["Kubernetes"],
        expected_matched=["python", "FastAPI"],
        expected_missing=["kubernetes"],
    )
    assert res["precision"] == 1.0
    assert res["recall"] == 1.0
    assert res["f1"] == 1.0
    assert res["tp"] == 3
    assert res["fp"] == 0
    assert res["fn"] == 0


def test_skill_metrics_penalizes_swapped_label() -> None:
    res = compute_skill_metrics(
        predicted_matched=["Python"],
        predicted_missing=["FastAPI"],
        expected_matched=["Python", "FastAPI"],
        expected_missing=[],
    )
    # ("matched", "python") is TP; ("missing", "fastapi") is FP; ("matched", "fastapi") is FN
    assert res["tp"] == 1
    assert res["fp"] == 1
    assert res["fn"] == 1
    assert res["precision"] == 0.5
    assert res["recall"] == 0.5
    assert res["f1"] == 0.5


def test_skill_metrics_empty_vs_empty() -> None:
    res = compute_skill_metrics([], [], [], [])
    assert res["precision"] == 1.0
    assert res["recall"] == 1.0
    assert res["f1"] == 1.0


def test_retrieval_metrics_recall_precision_mrr() -> None:
    res = compute_retrieval_metrics(
        retrieved_sections=["education", "experience", "projects", "skills"],
        expected_relevant_sections=["experience", "skills"],
        k=3,
    )
    # top 3: [education, experience, projects] -> 1 of 2 unique expected found; 1 of 3 relevant; first hit rank=2
    assert res["recall_at_k"] == 0.5
    assert res["precision_at_k"] == 0.3333
    assert res["mrr"] == 0.5
    assert res["first_relevant_rank"] == 2


def test_retrieval_metrics_no_hit() -> None:
    res = compute_retrieval_metrics(["education", "awards"], ["experience", "skills"], k=3)
    assert res["recall_at_k"] == 0.0
    assert res["precision_at_k"] == 0.0
    assert res["mrr"] == 0.0
    assert res["first_relevant_rank"] is None


def test_retrieval_metrics_duplicate_sections_in_top_k() -> None:
    res = compute_retrieval_metrics(["experience", "experience", "experience"], ["experience", "skills"], k=3)
    assert res["recall_at_k"] == 0.5
    assert res["precision_at_k"] == 1.0
    assert res["mrr"] == 1.0


def test_relevance_stats() -> None:
    stats = compute_relevance_stats([0.9, 0.7, 0.5, 0.2])
    assert stats["max_relevance"] == 0.9
    assert stats["avg_relevance"] == 0.575
    assert stats["avg_top3_relevance"] == 0.7
    empty = compute_relevance_stats([])
    assert empty == {"max_relevance": None, "avg_relevance": None, "avg_top3_relevance": None}


def test_score_in_range() -> None:
    assert check_score_in_range(75.0, [60, 90])["passed"] is True
    assert check_score_in_range(59.9, [60, 90])["passed"] is False
    assert check_score_in_range(None, [60, 90])["passed"] is False
    with pytest.raises(ValueError):
        check_score_in_range(50.0, [80, 20])


def test_calibration_and_inversion_detection() -> None:
    results = [
        {"id": "s1", "category": "strong", "score": 80.0},
        {"id": "s2", "category": "strong", "score": 30.0},
        {"id": "w1", "category": "weak", "score": 40.0},
        {"id": "w2", "category": "weak", "score": 10.0},
    ]
    cal = compute_calibration_metrics(results)
    assert cal["avg_strong"] == 55.0
    assert cal["avg_weak"] == 25.0
    assert cal["strong_weak_gap"] == 30.0
    assert cal["has_inversion"] is True
    assert len(cal["inversions"]) == 1
    assert cal["inversions"][0]["strong_id"] == "s2"
    assert cal["inversions"][0]["weak_id"] == "w1"


def test_stability_metrics() -> None:
    runs = [
        {
            "score": 66.7,
            "retrieved_sections": ["experience", "skills"],
            "matched_skills": ["Python"],
            "skills_to_review": ["AWS"],
            "judge": {"faithfulness": 1.0},
        },
        {
            "score": 66.7,
            "retrieved_sections": ["experience", "skills"],
            "matched_skills": ["Python"],
            "skills_to_review": ["AWS"],
            "judge": {"faithfulness": 0.8},
        },
    ]
    st = compute_stability_metrics(runs)
    assert st["repeats"] == 2
    assert st["section_order_identical"] is True
    assert st["skill_diff_identical"] is True
    assert st["faithfulness_spread"]["std"] == 0.1


def test_summarize_and_thresholds() -> None:
    case_results = [
        {
            "id": "s1",
            "category": "strong",
            "score": 90.0,
            "max_relevance": 0.85,
            "avg_relevance": 0.65,
            "avg_top3_relevance": 0.78,
            "judge": {
                "judge_error_count": 0,
                "by_type": {
                    "good_to_stay": {"total": 2, "evaluated": 2, "supported": 2},
                    "suggested_updates": {"total": 2, "evaluated": 2, "supported": 2},
                    "missing_requirements": {"total": 2, "evaluated": 2, "supported": 2},
                },
            },
            "metrics": {
                "skill": {"precision": 0.9, "recall": 0.85, "f1": 0.8743},
                "retrieval": {"recall_at_k": 1.0, "precision_at_k": 0.6667, "mrr": 1.0},
                "score_range": {"passed": True, "score": 90.0, "min": 70.0, "max": 100.0},
            },
        },
        {
            "id": "w1",
            "category": "weak",
            "score": 20.0,
            "max_relevance": 0.45,
            "avg_relevance": 0.30,
            "avg_top3_relevance": 0.38,
            "judge": {
                "judge_error_count": 1,
                "by_type": {
                    "good_to_stay": {"total": 2, "evaluated": 2, "supported": 2},
                    "suggested_updates": {"total": 2, "evaluated": 1, "supported": 1},
                    "missing_requirements": {"total": 2, "evaluated": 2, "supported": 1},
                },
            },
            "metrics": {
                "skill": {"precision": 0.9, "recall": 0.85, "f1": 0.8743},
                "retrieval": {"recall_at_k": 0.8, "precision_at_k": 0.6667, "mrr": 0.5},
                "score_range": {"passed": True, "score": 20.0, "min": 0.0, "max": 35.0},
            },
        },
    ]
    summary = summarize_results(case_results)
    assert summary["thresholds"]["skill_precision"]["status"] == "pass"
    assert summary["thresholds"]["strong_weak_gap"]["status"] == "pass"
    assert summary["thresholds"]["stay_faithfulness"]["status"] == "pass"
    assert summary["thresholds"]["updates_faithfulness"]["status"] == "pass"
    assert summary["thresholds"]["missing_faithfulness"]["status"] == "fail"
    assert summary["overall"]["judge_error_count"] == 1
    assert "faithfulness" not in summary["thresholds"]
    assert evaluate_thresholds({"stay_faithfulness": 0.5}, {"strong_weak_gap": 10.0})["stay_faithfulness"]["status"] == "fail"


async def test_judge_enforces_exact_quote_and_hallucination_flag() -> None:
    calls = 0

    async def fake_llm(settings, system_prompt, user_prompt):
        nonlocal calls
        calls += 1
        return """{
          "verdicts": [
            {
              "claim_id": 0,
              "supported": true,
              "quote": "Built FastAPI microservices",
              "reason": "Direct match."
            },
            {
              "claim_id": 1,
              "supported": false,
              "current_text_supported": true,
              "proposed_invents_fact": true,
              "quote": "",
              "reason": "Invented Kubernetes experience with needs_user_confirmation=false."
            },
            {
              "claim_id": 2,
              "supported": true,
              "requirement_in_jd": true,
              "absent_in_profile_skills": true,
              "quote": "Terraform",
              "reason": "In JD and absent from profile skills."
            }
          ]
        }"""

    settings = get_settings().model_copy(update={"llm_api_key": "test"})
    profile = {"skills": [{"raw_name": "FastAPI"}], "experience": [{"achievements": ["Built FastAPI microservices"]}]}
    passages = [{"section": "experience", "text": "Built FastAPI microservices"}]
    ai_review = {
        "good_to_stay": [{"area": "FastAPI", "detail": "Strong", "resume_evidence": "Built FastAPI microservices"}],
        "suggested_updates": [
            {
                "section": "experience",
                "priority": "high",
                "current_text": "",
                "proposed_text": "Led Kubernetes platform migration",
                "reason": "JD wants K8s",
                "needs_user_confirmation": False,
            }
        ],
        "missing_requirements": [{"requirement": "Terraform", "importance": "preferred", "note": "Not found."}],
    }
    res = await judge_ai_review(
        settings,
        profile,
        passages,
        ai_review,
        job_description="Looking for FastAPI and Terraform experience.",
        llm_callable=fake_llm,
    )
    assert calls == 1
    assert res["llm_calls"] == 1
    assert res["has_job_description"] is True
    assert res["total_claims"] == 3
    assert res["supported_claims"] == 2
    assert res["hallucination_count"] == 1
    assert res["by_type"]["good_to_stay"]["faithfulness_pct"] == 100.0
    assert res["by_type"]["suggested_updates"]["faithfulness_pct"] == 0.0
    assert res["by_type"]["suggested_updates"]["invented_without_confirmation"] == 1
    assert res["by_type"]["missing_requirements"]["faithfulness_pct"] == 100.0
    assert res["claims"][0]["quote_verified"] is True
    assert res["claims"][1]["hallucination_fail"] is True
    assert res["claims"][2]["quote_verified"] is True


def test_tracer_local_fallback(monkeypatch) -> None:
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    tracer = EvalTracer(
        case_id="case_01",
        category="strong",
        resume_id="00000000-0000-0000-0000-000000000001",
        parser_version="llm:qwen/qwen3.7-flash:free",
    )
    tracer.record_span("embed_jd", duration_ms=12, attributes={"cache_hit": True})
    out = tracer.finish(status="ok", summary={"score": 80.0})
    assert out["langfuse_active"] is False
    assert out["tags"]["chunking_version"] == CHUNKING_VERSION
    assert out["tags"]["parser_version"] == "llm:qwen/qwen3.7-flash:free"
    assert out["spans"][0]["name"] == "embed_jd"


def test_quote_verification_handles_ellipsis_prefixes_and_json_keys() -> None:
    corpus = "python django postgresql redis aws lambda start date feb 2026 built fastapi microservices"
    tokens = set(corpus.split())
    quote = 'Skills: Python, Django... start_date: "Feb 2026"; Built FastAPI microservices'
    res = verify_quote_fragments(quote, corpus, tokens)
    assert res["verified"] is True
    assert res["passed_fragments"] == res["fragments"]


def test_parse_and_repair_json_object_handles_fences_prose_and_trailing_commas() -> None:
    raw = 'Here is the audit:\n```json\n{"verdicts": [{"claim_id": 0, "supported": true,},]}\n```\nDone.'
    parsed = parse_and_repair_json_object(raw)
    assert parsed["verdicts"][0]["claim_id"] == 0


async def test_judge_excludes_judge_errors_and_honors_user_confirmation() -> None:
    calls = 0

    async def fake_llm(settings, system_prompt, user_prompt):
        nonlocal calls
        calls += 1
        if calls == 1:
            return """{
              "verdicts": [
                {"claim_id": 0, "supported": true, "quote": "Built FastAPI... microservices", "reason": "Paraphrase match."},
                {"claim_id": 1, "supported": false, "current_text_supported": true, "proposed_invents_fact": true, "quote": "", "reason": "Adds SQL with confirmation."}
              ]
            }"""
        # Force parse failure on second batch even after retry
        return "NOT JSON AT ALL"

    settings = get_settings().model_copy(update={"llm_api_key": "test"})
    profile = {"skills": [{"raw_name": "FastAPI"}]}
    passages = [{"section": "experience", "text": "Built FastAPI microservices"}]
    ai_review = {
        "good_to_stay": [{"area": "FastAPI", "detail": "Strong", "resume_evidence": "Built FastAPI"}],
        "suggested_updates": [
            {
                "section": "skills",
                "priority": "low",
                "current_text": "FastAPI",
                "proposed_text": "FastAPI, SQL",
                "reason": "JD asks for SQL",
                "needs_user_confirmation": True,
            }
        ],
        "missing_requirements": [{"requirement": "Terraform", "importance": "preferred", "note": "Not found."}],
    }
    res = await judge_ai_review(
        settings,
        profile,
        passages,
        ai_review,
        job_description="Looking for FastAPI, SQL, Terraform.",
        batch_size=2,
        llm_callable=fake_llm,
    )
    assert res["judge_error_count"] == 1
    assert res["evaluated_claims"] == 2
    assert res["by_type"]["good_to_stay"]["faithfulness_pct"] == 100.0
    assert res["by_type"]["suggested_updates"]["faithfulness_pct"] == 100.0
    assert res["by_type"]["suggested_updates"]["invented_without_confirmation"] == 0
    assert res["by_type"]["missing_requirements"]["faithfulness_pct"] is None
    assert res["by_type"]["missing_requirements"]["judge_error_count"] == 1
    assert res["claims"][2]["supported"] is None
    assert res["claims"][2]["judge_status"] == "judge_error"


def test_default_cases_yaml_schema_valid() -> None:
    cases, errors, todos = validate_cases_file(Path("evals/cases.yaml"))
    assert len(cases) == 12
    assert errors == []
    assert todos == []
