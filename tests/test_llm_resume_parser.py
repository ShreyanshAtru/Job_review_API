from talent_api.core.config import get_settings
from talent_api.schemas.resume_extraction import ResumeExtractionInput, ResumeExtractionOutput
from talent_api.services.document_parser import extract_contact_info
from talent_api.services.llm_client import LLMClientError, OpenAICompatibleLLMClient
from talent_api.services.llm_resume_parser import parse_resume_with_llm_or_fallback


def test_extract_contact_info_reads_classic_centered_header() -> None:
    raw_pages = {
        1: "\n".join(
            [
                "Shreyansh Jain",
                "Backend Software Engineer | Python | AWS | Generative AI",
                "Kota, Rajasthan, India | candidate@example.com | +91-9876543210",
                "LinkedIn | GitHub",
                "Summary",
                "Senior Software Developer with 4 years of experience.",
            ]
        )
    }
    links = [
        "https://linkedin.com/in/example-user",
        "https://github.com/example-user",
    ]
    contact = extract_contact_info(raw_pages, links)
    assert contact["full_name"] == "Shreyansh Jain"
    assert contact["headline"] == "Backend Software Engineer | Python | AWS | Generative AI"
    assert contact["location"] == "Kota, Rajasthan, India"
    assert contact["email"] == "candidate@example.com"
    assert contact["phone"] == "+91-9876543210"
    assert contact["linkedin_url"] == "https://linkedin.com/in/example-user"
    assert contact["github_url"] == "https://github.com/example-user"


async def test_llm_resume_parser_uses_pydantic_io_and_extracts_personal_details(monkeypatch) -> None:
    captured_inputs: list[str] = []
    pages = {
        1: "\n".join(
            [
                "Shreyansh Jain",
                "Backend Software Engineer | Python | AWS",
                "Kota, Rajasthan, India | candidate@example.com | +91-9876543210",
                "Summary",
                "Backend engineer experienced in Python and AWS.",
                "Experience",
                "Backend Developer — Remedo.io  Noida, India",
                "Feb 2026 - Oct 2026",
                "- Built Kafka event pipelines for clinical events.",
                "Projects",
                "Snipcast — Local video pipeline",
                "- Created FastAPI + FFmpeg repurposing pipeline.",
                "Education",
                "Bachelor of Technology — Rajasthan Technical University  Aug 2018 - 2022",
                "Skills",
                "Languages: Python, JavaScript",
                "Cloud: AWS Lambda, SQS",
            ]
        )
    }

    async def fake_complete_json(self, system_prompt: str, user_prompt: str) -> str:
        captured_inputs.append(user_prompt)
        # Validate outbound LLM payload against strict Pydantic input schema.
        parsed_input = ResumeExtractionInput.model_validate_json(user_prompt)
        assert parsed_input.resume_pages[0].page == 1
        assert "https://github.com/example" in parsed_input.known_links
        raw_json = """{
          "personal_details": {
            "full_name": "Shreyansh Jain",
            "headline": "Backend Software Engineer | Python | AWS",
            "email": "candidate@example.com",
            "phone": "+91-9876543210",
            "location": "Kota, Rajasthan, India",
            "linkedin_url": "https://linkedin.com/in/example",
            "github_url": "https://github.com/example"
          },
          "professional_summary": "Backend engineer experienced in Python and AWS.",
          "skills": [
            {"raw_name": "Python", "category": "Languages", "source_page": 1, "evidence_quote": "Languages: Python, JavaScript"},
            {"raw_name": "AWS Lambda", "category": "Cloud", "source_page": 1, "evidence_quote": "Cloud: AWS Lambda, SQS"}
          ],
          "experience": [
            {
              "title": "Backend Developer",
              "employer": "Remedo.io",
              "location": "Noida, India",
              "start_date_text": "Feb 2026",
              "end_date_text": "Oct 2026",
              "is_current": false,
              "achievements": ["Built Kafka event pipelines for clinical events."],
              "source_page": 1,
              "evidence_quote": "Backend Developer — Remedo.io"
            }
          ],
          "projects": [
            {
              "name": "Snipcast",
              "subtitle": "Local video pipeline",
              "achievements": ["Created FastAPI + FFmpeg repurposing pipeline."],
              "url": "https://github.com/example/Snipcast",
              "skills": ["FastAPI", "FFmpeg"],
              "source_page": 1,
              "evidence_quote": "Snipcast — Local video pipeline"
            }
          ],
          "education": [
            {
              "degree": "Bachelor of Technology",
              "field_of_study": null,
              "institution": "Rajasthan Technical University",
              "start_date_text": "Aug 2018",
              "end_date_text": "2022",
              "source_page": 1,
              "evidence_quote": "Rajasthan Technical University"
            }
          ]
        }"""
        ResumeExtractionOutput.model_validate_json(raw_json)
        return raw_json

    monkeypatch.setattr(OpenAICompatibleLLMClient, "complete_json", fake_complete_json)
    settings = get_settings().model_copy(
        update={"llm_api_key": "test-key", "llm_model": "qwen/qwen4-max"}
    )
    profile, contact, version = await parse_resume_with_llm_or_fallback(
        pages, settings, known_links=["https://github.com/example"]
    )

    assert len(captured_inputs) == 1
    assert version == "llm:qwen/qwen4-max"
    assert contact is not None
    assert contact.full_name == "Shreyansh Jain"
    assert contact.phone == "+91-9876543210"
    assert contact.location == "Kota, Rajasthan, India"
    assert profile.contact is None  # kept out of profile_json / vectors
    assert profile.experience[0].title == "Backend Developer"
    assert profile.experience[0].employer == "Remedo.io"
    assert profile.experience[0].location == "Noida, India"
    assert profile.projects[0].subtitle == "Local video pipeline"
    assert profile.projects[0].url == "https://github.com/example/Snipcast"
    assert profile.skills[0].category == "Languages"
    assert profile.skills[1].category == "Cloud"
    assert len(profile.education) == 1


async def test_llm_resume_parser_falls_back_to_rules_v2_on_error(monkeypatch) -> None:
    pages = {
        1: "\n".join(
            [
                "Skills",
                "Languages: Python, PostgreSQL",
                "Experience",
                "Backend Engineer",
                "Acme Corp",
                "Jan 2023 - Present",
                "- Built REST APIs with FastAPI.",
            ]
        )
    }

    async def failing_complete_json(self, system_prompt: str, user_prompt: str) -> str:
        raise LLMClientError("LLM unavailable")

    monkeypatch.setattr(OpenAICompatibleLLMClient, "complete_json", failing_complete_json)
    settings = get_settings().model_copy(update={"llm_api_key": "test-key"})
    profile, contact, version = await parse_resume_with_llm_or_fallback(pages, settings)

    assert version == "rules-v2"
    assert contact is None
    assert profile.experience[0].title == "Backend Engineer"
    assert profile.experience[0].employer == "Acme Corp"
