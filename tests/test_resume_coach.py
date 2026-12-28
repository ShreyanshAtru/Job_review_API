import json
import uuid

from talent_api.core.config import get_settings
from talent_api.schemas.retrieval import SearchHit
from talent_api.services.llm_client import LLMClientError, OpenAICompatibleLLMClient
from talent_api.services.resume_coach_service import ResumeCoachService


async def test_coach_returns_unconfigured_without_api_key() -> None:
    settings = get_settings().model_copy(update={"llm_api_key": None})
    review, status = await ResumeCoachService(settings).review({}, [], "Python backend role")
    assert review is None
    assert status == "unconfigured"


async def test_coach_parses_fenced_json_and_strips_contact_info(monkeypatch) -> None:
    captured_prompts: list[str] = []

    async def fake_complete_json(self, system_prompt: str, user_prompt: str) -> str:
        captured_prompts.append(user_prompt)
        return """```json
        {
          "overall_summary": "Strong backend API alignment; container deployment details are not shown.",
          "good_to_stay": [
            {
              "area": "FastAPI backend experience",
              "detail": "Directly matches the API development requirement.",
              "resume_evidence": "Built FastAPI services"
            }
          ],
          "suggested_updates": [
            {
              "section": "summary",
              "priority": "high",
              "current_text": "Backend engineer.",
              "proposed_text": "Backend engineer experienced with FastAPI and PostgreSQL services.",
              "reason": "Highlights existing matched skills in the opening summary.",
              "needs_user_confirmation": false
            }
          ],
          "missing_requirements": [
            {
              "requirement": "Kubernetes",
              "importance": "preferred",
              "note": "Not found in this resume."
            }
          ]
        }
        ```"""

    monkeypatch.setattr(OpenAICompatibleLLMClient, "complete_json", fake_complete_json)
    settings = get_settings().model_copy(
        update={"llm_api_key": "test-token", "llm_model": "qwen/qwen4-max"}
    )
    profile = {
        "contact": {"full_name": "Secret Name", "email": "secret@example.com", "phone": "555-0199"},
        "professional_summary": "Backend engineer.",
        "skills": [{"raw_name": "FastAPI"}, {"raw_name": "PostgreSQL"}],
        "experience": [
            {
                "title": "Software Engineer",
                "employer": "Acme",
                "achievements": ["Built FastAPI services"],
            }
        ],
    }
    hits = [
        SearchHit(
            resume_id=uuid.uuid4(),
            display_name="resume.pdf",
            section="experience",
            chunk_index=0,
            content="Built FastAPI services",
            relevance=0.88,
        )
    ]

    review, status = await ResumeCoachService(settings).review(
        profile, hits, "Looking for FastAPI, PostgreSQL, and Kubernetes."
    )

    assert status == "ok"
    assert review is not None
    assert review.model == "qwen/qwen4-max"
    assert len(review.good_to_stay) == 1
    assert review.suggested_updates[0].section == "summary"
    assert review.missing_requirements[0].importance == "preferred"
    prompt_payload = json.loads(captured_prompts[0])
    assert "contact" not in prompt_payload["redacted_resume_profile"]
    assert "secret@example.com" not in captured_prompts[0]
    assert "555-0199" not in captured_prompts[0]


async def test_coach_falls_back_gracefully_on_llm_error(monkeypatch) -> None:
    async def failing_complete_json(self, system_prompt: str, user_prompt: str) -> str:
        raise LLMClientError("LLM request failed (503).")

    monkeypatch.setattr(OpenAICompatibleLLMClient, "complete_json", failing_complete_json)
    settings = get_settings().model_copy(update={"llm_api_key": "test-token"})
    review, status = await ResumeCoachService(settings).review({}, [], "Python backend role")
    assert review is None
    assert status == "failed"
