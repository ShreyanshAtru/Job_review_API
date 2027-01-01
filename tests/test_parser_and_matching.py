from shared.eval_metrics import evaluate_match, evaluate_profile
from talent_api.core.config import Settings
from talent_api.domain.normalization import canonical_skill, expand_canonical_skills
from talent_api.services.resume_profile_parser import parse_resume_profile
from talent_api.services.resume_retrieval_service import _known_skills


def test_parser_strips_skill_category_prefixes_and_avoids_duplicate_summary() -> None:
    page_text = {
        1: "\n".join(
            [
                "Profile",
                "Backend engineer focused on Python APIs and reliable services.",
                "Tech Stack",
                "Languages: Python, PostgreSQL, C++, C#",
                "Experience",
                "Senior Backend Engineer",
                "Acme Labs",
                "Jan 2022 - Present",
                "- Built FastAPI services handling 10k requests per minute",
                "- Reduced database query latency by 40 percent",
                "Education",
                "Example University - B.Tech Computer Science",
                "2016 - 2020",
            ]
        )
    }

    profile = parse_resume_profile(page_text)

    assert profile.professional_summary == "Backend engineer focused on Python APIs and reliable services."
    assert [skill.raw_name for skill in profile.skills] == ["Python", "PostgreSQL", "C++", "C#"]
    assert len(profile.experience) == 1
    role = profile.experience[0]
    assert role.title == "Senior Backend Engineer"
    assert role.employer == "Acme Labs"
    assert role.summary is None
    assert len(role.achievements) == 2
    assert role.is_current is True
    assert len(profile.education) == 1


def test_parser_handles_location_with_date_wrapped_bullets_and_multiline_projects() -> None:
    page_text = {
        1: "\n".join(
            [
                "SKILLS",
                "Languages: Python, PostgreSQL, FastAPI",
                "EXPERIENCE",
                "Senior Software Developer",
                "Acme Technologies",
                "Noida, India  Feb 2026 - Present",
                "- Build and maintain webhook integrations connecting",
                "external systems to our platform.",
                "- Enhanced agent accuracy improving query handling by",
                "30 percent across production workflows.",
                "PROJECTS",
                "Snipcast (Clipdesk)",
                "Local video-to-YouTube pipeline",
                "Full-stack pipeline (React UI + FastAPI server) that clips long videos into 1080x1920",
                "MP4s via FFmpeg and schedules uploads.",
                "Geo-location Address Book",
                "Built an address lookup app using FastAPI and PostgreSQL.",
                "EDUCATION",
                "Bachelor of Technology — Rajasthan Technical University",
                "Aug 2018 - 2022",
            ]
        )
    }

    profile = parse_resume_profile(page_text)

    assert len(profile.experience) == 1
    role = profile.experience[0]
    assert role.title == "Senior Software Developer"
    assert role.employer == "Acme Technologies"
    assert role.location == "Noida, India"
    assert "connecting external systems" in role.achievements[0]
    assert "handling by 30 percent" in role.achievements[1]
    assert [project.name for project in profile.projects] == [
        "Snipcast (Clipdesk)",
        "Geo-location Address Book",
    ]
    assert "MP4s via FFmpeg" in (profile.projects[0].summary or "")
    assert len(profile.education) == 1

    metrics = evaluate_profile(profile.model_dump(mode="json"), page_text)
    assert metrics["health_status"] == "good"
    assert metrics["location_as_title_count"] == 0
    assert metrics["truncated_bullet_count"] == 0
    assert metrics["quote_validity_rate"] == 100.0


def test_eval_metrics_flags_legacy_parser_anomalies_and_unverified_ai_quotes() -> None:
    broken_profile = {
        "professional_summary": "Backend engineer.",
        "skills": [{"raw_name": "Languages: Python"}],
        "experience": [
            {
                "title": "Noida, India",
                "employer": None,
                "start_date_text": "Feb 2026",
                "achievements": ["Built integrations connecting"],
            }
        ],
        "education": [
            {"institution": "Example University", "degree": "B.Tech"},
            {"institution": "Example University", "degree": "B.Tech", "start_date_text": "2018"},
        ],
        "projects": [],
    }

    profile_eval = evaluate_profile(broken_profile)
    assert profile_eval["health_status"] == "needs_reparse"
    assert profile_eval["location_as_title_count"] == 1
    assert profile_eval["skill_prefix_noise_count"] == 1
    assert profile_eval["duplicate_education_count"] == 1
    assert profile_eval["truncated_bullet_count"] == 1

    match_eval = evaluate_match(
        broken_profile,
        matched_skills=["Python"],
        missing_skills=["Docker"],
        evidence_hits=[{"section": "experience", "content": "Built integrations", "relevance": 0.8}],
        ai_review={
            "good_to_stay": [
                {"area": "Integrations", "detail": "ok", "resume_evidence": "Built integrations"},
                {"area": "Fake", "detail": "hallucinated", "resume_evidence": "Led 50-person Kubernetes team"},
            ]
        },
    )
    assert match_eval["skill_coverage_pct"] == 50.0
    assert match_eval["ai_quote_grounding_pct"] == 50.0
    assert match_eval["ai_unverified_quotes"] == ["Led 50-person Kubernetes team"]


def test_known_skills_matches_expanded_taxonomy_safely() -> None:
    jd = "Looking for FastAPI, Django, Docker, CI/CD, PostgreSQL., .NET, C++, and JavaScript."
    found = _known_skills(jd)

    assert {"FastAPI", "Django", "Docker", "CI/CD", "PostgreSQL", ".NET", "C++", "JavaScript"} <= found
    assert "Java" not in found


def test_canonical_skill_strips_parenthetical_qualifiers() -> None:
    assert canonical_skill("Python(Basics)") == "Python"
    assert canonical_skill("Java(8/11/17)") == "Java"
    assert canonical_skill("AWS (EC2, S3)") == "AWS"


def test_expanded_taxonomy_and_parent_implications() -> None:
    jd = "Looking for REST APIs, LangGraph, Hugging Face, Vector Databases, AWS Lambda, and GitHub Actions."
    found = _known_skills(jd)
    assert {"REST API", "LangGraph", "HuggingFace", "Vector Databases", "AWS Lambda", "GitHub Actions"} <= found
    expanded = expand_canonical_skills(["AWS Lambda", "GitHub Actions"])
    assert {"AWS Lambda", "AWS", "GitHub Actions", "GitHub"} <= expanded


def test_settings_falls_back_to_puter_token_when_llm_api_key_is_blank(monkeypatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("PUTER_AUTH_TOKEN", "puter-test-token")
    cfg = Settings(_env_file=None)
    assert cfg.llm_api_key == "puter-test-token"
