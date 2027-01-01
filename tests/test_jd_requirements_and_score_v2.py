from shared.eval_metrics import compute_score_v2, evaluate_match
from talent_api.domain.jd_requirements import extract_known_skills, parse_jd_requirements
from talent_api.domain.normalization import is_parser_stale, union_profile_and_chunk_skills


def test_parse_jd_or_groups_and_slash_protection() -> None:
    reqs = parse_jd_requirements(
        "Build APIs with Django/Flask/FastAPI, vector DBs like Pinecone or PGVector, "
        "and CI/CD pipelines using GitHub/GitLab, Jenkins, or Docker."
    )
    assert "CI/CD" in reqs["mandatory"]
    assert ["Django", "FastAPI", "Flask"] in reqs["or_groups"]
    assert ["Pinecone", "pgvector"] in reqs["or_groups"]
    assert ["Docker", "GitHub", "GitLab", "Jenkins"] in reqs["or_groups"]
    # OR-group members must not remain in mandatory/preferred lists.
    for skill in ("Django", "Flask", "FastAPI", "Pinecone", "pgvector"):
        assert skill not in reqs["mandatory"]
        assert skill not in reqs["preferred"]


def test_parse_jd_no_headings_inline_plus_and_or() -> None:
    jd = (
        "Python Developer using Django, Flask, or FastAPI with PostgreSQL and LangChain. "
        "Use Pinecone or PGVector for RAG. Follow CI/CD with GitHub/GitLab, Jenkins, or Docker. "
        "Experience with AWS/GCP/Azure is a plus."
    )
    reqs = parse_jd_requirements(jd)
    assert "Python" in reqs["mandatory"]
    assert "PostgreSQL" in reqs["mandatory"]
    assert "LangChain" in reqs["mandatory"]
    assert "RAG" in reqs["mandatory"]
    assert "CI/CD" in reqs["mandatory"]
    assert ["AWS", "Azure", "GCP"] in reqs["or_groups"]
    aws_idx = reqs["or_groups"].index(["AWS", "Azure", "GCP"])
    assert reqs["or_group_sections"][aws_idx] == "preferred"


def test_parse_jd_preferred_section_heading_inline() -> None:
    jd = (
        "Mandatory Skills: Strong Python, RAG, and REST APIs. "
        "Preferred Skills: Experience with PyTorch or TensorFlow, and Docker."
    )
    reqs = parse_jd_requirements(jd)
    assert {"Python", "RAG", "REST API"} <= set(reqs["mandatory"])
    assert "Docker" in reqs["preferred"]
    assert ["PyTorch", "TensorFlow"] in reqs["or_groups"]
    pt_idx = reqs["or_groups"].index(["PyTorch", "TensorFlow"])
    assert reqs["or_group_sections"][pt_idx] == "preferred"


def test_parse_jd_negation_guard_excludes_python() -> None:
    reqs = parse_jd_requirements(
        "We need Java Developer with Spring Boot and Kafka. No Python required. Redis not required."
    )
    assert "Java" in reqs["mandatory"]
    assert "Spring Boot" in reqs["mandatory"]
    assert "Kafka" in reqs["mandatory"]
    assert "Python" not in reqs["mandatory"]
    assert "Python" not in reqs["preferred"]
    assert "Python" in reqs["excluded"]
    assert "Redis" in reqs["excluded"]


def test_parse_jd_kubernetes_is_a_plus() -> None:
    reqs = parse_jd_requirements("Must know Python and Docker. Kubernetes is a plus.")
    assert "Python" in reqs["mandatory"]
    assert "Docker" in reqs["mandatory"]
    assert "Kubernetes" in reqs["preferred"]
    assert "Kubernetes" not in reqs["mandatory"]


def test_score_v2_formula_b_and_zero_denominator() -> None:
    reqs = {
        "mandatory": ["Python", "PostgreSQL"],
        "preferred": ["Kubernetes"],
        "or_groups": [["Django", "FastAPI", "Flask"]],
        "or_group_sections": ["mandatory"],
    }
    res = compute_score_v2({"Python", "FastAPI"}, reqs)
    # earned = 1.0 (Python) + 1.0 (OR group) = 2.0; possible = 2.0 + 0.3 + 1.0 = 3.3
    assert res["score"] == round((2.0 / 3.3) * 100, 1)
    bd = res["score_breakdown"]
    assert bd["mandatory_matched"] == 1
    assert bd["mandatory_total"] == 2
    assert bd["preferred_matched"] == 0
    assert bd["preferred_total"] == 1
    assert bd["or_matched"] == 1
    assert bd["or_total"] == 1
    # Missing mandatory MUST come before missing preferred.
    assert res["skills_to_review"] == ["PostgreSQL", "Kubernetes"]

    empty = compute_score_v2({"Python"}, {"mandatory": [], "preferred": [], "or_groups": []})
    assert empty["score"] is None
    ev = evaluate_match({}, [], [], [], score_breakdown=empty["score_breakdown"])
    assert ev["skill_coverage_pct"] is None


def test_union_profile_and_chunk_skills_and_stale_check() -> None:
    profile = {"skills": [{"raw_name": "Languages: Python"}, {"raw_name": "AWS Lambda"}]}
    chunks = ["Built REST APIs with Django REST Framework, MCP, and Prompt Engineering."]
    skills, sources = union_profile_and_chunk_skills(profile, chunks, extract_known_skills)
    assert {"Python", "AWS Lambda", "AWS", "REST API", "Django REST Framework", "Django", "MCP", "Prompt Engineering"} <= skills
    assert sources["Python"] == "profile"
    assert sources["REST API"] == "chunk_scan"
    assert sources["Django REST Framework"] == "chunk_scan"
    assert sources["AWS"] == "parent"
    assert sources["Django"] in {"chunk_scan", "parent"}
    # Does not mutate profile_json
    assert len(profile["skills"]) == 2

    assert is_parser_stale("rules-v1") is True
    assert is_parser_stale("rules-v2") is True
    assert is_parser_stale("llm:qwen/qwen3.7-flash:free") is False
