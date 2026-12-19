from datetime import date
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from talent_api.domain.experience import total_experience_months
from talent_api.domain.normalization import canonical_skill, normalize_year_month
from talent_api.schemas.resume import Experience, ResumeProfile, validate_evidence


def _experience(
    title: str,
    start_date: str,
    end_date: str | None,
    *,
    is_current: bool = False,
) -> Experience:
    return Experience(
        title=title,
        start_date=start_date,
        end_date=end_date,
        is_current=is_current,
        evidence=[{"source_page": 1, "evidence_quote": f"Worked as {title} at Example Corp"}],
    )


def test_dates_normalize_to_year_month_without_inventing_unknown_month() -> None:
    assert normalize_year_month("March 2021") == "2021-03"
    assert normalize_year_month("03/2021") == "2021-03"
    assert normalize_year_month("2021") is None
    with pytest.raises(ValueError):
        _experience("Engineer", "2021-15", "2022-02")


def test_skill_aliases_use_canonical_names() -> None:
    assert canonical_skill("ReactJS") == "React"
    assert canonical_skill("react.js") == "React"
    assert canonical_skill("K8s") == "Kubernetes"


def test_overlapping_roles_are_counted_once() -> None:
    fixture = json.loads((Path(__file__).parent / "fixtures/overlapping_roles.json").read_text())
    profile = ResumeProfile.model_validate(fixture)
    assert total_experience_months(profile.experience, as_of=date(2025, 1, 1)) == 30


def test_missing_fields_fixture_keeps_incomplete_dates_unknown() -> None:
    fixture = json.loads((Path(__file__).parent / "fixtures/missing_fields.json").read_text())
    profile = ResumeProfile.model_validate(fixture)
    assert profile.contact is None
    assert profile.experience[0].start_date is None
    assert profile.education[0].degree is None


def test_multi_column_fixture_preserves_column_text_for_later_layout_parser() -> None:
    fixture = json.loads((Path(__file__).parent / "fixtures/multi_column_text.json").read_text())
    assert len(fixture["columns"]) == 2
    assert "Backend Engineer" in fixture["expected_reading_order"]
    assert "React.js" in fixture["expected_reading_order"]


def test_current_role_uses_supplied_as_of_month() -> None:
    roles = [_experience("Engineer", "2024-01", None, is_current=True)]
    assert total_experience_months(roles, as_of=date(2024, 12, 1)) == 12


def test_resume_schema_rejects_end_date_before_start_date() -> None:
    with pytest.raises(ValidationError, match="end_date must not be before start_date"):
        _experience("Engineer", "2022-02", "2021-12")


def test_resume_schema_rejects_unsupported_fields() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        ResumeProfile.model_validate({"candidate_score": 0.99})


def test_evidence_quotes_must_be_present_in_source_page() -> None:
    profile = ResumeProfile.model_validate(
        {
            "experience": [
                {
                    "title": "Backend Engineer",
                    "employer": "Example Corp",
                    "start_date": "Jan 2022",
                    "end_date": "Dec 2023",
                    "evidence": [
                        {
                            "source_page": 1,
                            "evidence_quote": "Built and maintained backend APIs",
                        }
                    ],
                }
            ]
        }
    )

    assert validate_evidence(
        profile,
        {1: "Example Corp — Backend Engineer. Built and maintained backend APIs."},
    ) == []
    assert validate_evidence(profile, {1: "Backend Engineer at Example Corp."}) == [
        "experience[0]: quote not found on source page 1"
    ]
