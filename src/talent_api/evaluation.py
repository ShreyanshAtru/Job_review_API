"""CLI evaluation runner for resume parsing quality and JD skill coverage.

Usage:
    venv/bin/python -m talent_api.evaluation documents/Shreyanshs_Resume.pdf
    venv/bin/python -m talent_api.evaluation resume.pdf --jd job.txt
"""

import argparse
from pathlib import Path
import time

from shared.eval_metrics import evaluate_match, evaluate_profile
from talent_api.domain.normalization import canonical_skill
from talent_api.services.document_parser import extract_resume_pages
from talent_api.services.resume_profile_parser import parse_resume_profile
from talent_api.services.resume_retrieval_service import _known_skills


def run_eval(resume_path: Path, jd_path: Path | None = None) -> int:
    started = time.perf_counter()
    content = resume_path.read_bytes()
    pages = extract_resume_pages(content, resume_path.suffix.lower())
    profile = parse_resume_profile(pages)
    parse_ms = int((time.perf_counter() - started) * 1000)

    profile_dict = profile.model_dump(mode="json")
    metrics = evaluate_profile(profile_dict, pages)

    print(f"=== Extraction Eval: {resume_path.name} (parser=rules-v2, {parse_ms} ms) ===")
    print(f"Health status           : {metrics['health_status']}")
    print(f"Sections covered        : {metrics['sections_present']}/{metrics['sections_total']} {metrics['section_coverage']}")
    print(f"Counts                  : skills={metrics['skills_count']} exp={metrics['experience_count']} proj={metrics['projects_count']} edu={metrics['education_count']}")
    print(f"Experience completeness : {metrics['experience_completeness_pct']}%")
    print(f"Evidence quote validity : {metrics['quote_validity_rate']}% ({metrics['valid_quotes']}/{metrics['total_quotes']})")
    print(f"Location-as-title bugs  : {metrics['location_as_title_count']}")
    print(f"Skill-prefix noise      : {metrics['skill_prefix_noise_count']}")
    print(f"Duplicate education     : {metrics['duplicate_education_count']}")
    print(f"Truncated bullets       : {metrics['truncated_bullet_count']}")
    if metrics["anomalies"]:
        print("Anomalies:")
        for note in metrics["anomalies"]:
            print(f"  - {note}")

    if jd_path:
        jd_text = jd_path.read_text(encoding="utf-8")
        present = {canonical_skill(s.raw_name) for s in profile.skills}
        required = _known_skills(jd_text)
        matched = sorted(required & present)
        missing = sorted(required - present)
        match_metrics = evaluate_match(profile_dict, matched, missing, [])
        print(f"\n=== JD Coverage Eval: {jd_path.name} ===")
        print(f"Skill coverage          : {match_metrics['skill_coverage_pct']}% ({len(matched)}/{match_metrics['total_jd_skills']})")
        print(f"Matched skills          : {', '.join(matched) or 'none'}")
        print(f"Missing (to review)     : {', '.join(missing) or 'none'}")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate resume parsing and JD skill coverage.")
    parser.add_argument("resume", type=Path, help="Path to a PDF or DOCX resume.")
    parser.add_argument("--jd", type=Path, default=None, help="Optional path to a plain-text job description.")
    args = parser.parse_args()
    return run_eval(args.resume, args.jd)


if __name__ == "__main__":
    raise SystemExit(main())
