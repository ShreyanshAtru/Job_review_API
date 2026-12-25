"""Conservative rules-based extraction into the validated resume profile schema."""

import re

from talent_api.domain.normalization import normalize_year_month
from talent_api.schemas.resume import (
    Education,
    EvidenceQuote,
    Experience,
    Project,
    ResumeProfile,
    Skill,
    validate_evidence,
)
from talent_api.services.document_parser import HEADING_RE, SECTION_HEADINGS

DATE_TOKEN = r"(?:[A-Za-z]{3,9}[.]?\s+\d{4}|\d{1,2}/\d{4}|\d{4}[-/]\d{1,2}|\d{4}|present|current|now)"
DATE_RANGE_RE = re.compile(rf"(?P<start>{DATE_TOKEN})\s*(?:to|[-–—])\s*(?P<end>{DATE_TOKEN})", re.IGNORECASE)
DATE_TOKEN_RE = re.compile(DATE_TOKEN, re.IGNORECASE)
BULLET_RE = re.compile(r"^\s*(?:[•●▪◦*-]|\d+[.)])\s*")


def parse_resume_profile(page_text: dict[int, str]) -> ResumeProfile:
    """Extract only claims with a source quote that can be checked against the resume."""
    sections: dict[str, list[tuple[int, str]]] = {"general": []}
    section = "general"
    for page_number, text in page_text.items():
        for line in text.splitlines():
            stripped = line.strip()
            match = HEADING_RE.match(stripped)
            heading = match.group(1).strip().casefold() if match else ""
            canonical = SECTION_HEADINGS.get(heading)
            if canonical:
                section = canonical
                sections.setdefault(section, [])
            elif stripped:
                sections.setdefault(section, []).append((page_number, stripped))

    summary_lines = [line for _, line in sections.get("summary", [])]
    summary = " ".join(summary_lines).strip()[:2400] or None

    skills: list[Skill] = []
    seen_skills: set[str] = set()
    for page, line in sections.get("skills", []):
        if len(line) > 600:
            continue
        for candidate in re.split(r"[,;|•\u2022\t]+", BULLET_RE.sub("", line)):
            candidate = candidate.strip(" .:-")
            key = re.sub(r"\W+", "", candidate.casefold())
            if len(candidate) < 2 or len(candidate) > 80 or key in seen_skills or not _has_quote(line):
                continue
            seen_skills.add(key)
            skills.append(
                Skill(raw_name=candidate, confidence=0.78, evidence=[EvidenceQuote(source_page=page, evidence_quote=line)])
            )
            if len(skills) >= 80:
                break

    experience = _parse_experience(sections.get("experience", []))
    education = _parse_education(sections.get("education", []))
    projects = _parse_projects(sections.get("projects", []))
    profile = ResumeProfile(
        contact=None,
        professional_summary=summary,
        skills=skills,
        experience=experience,
        education=education,
        projects=projects,
    )
    issues = validate_evidence(profile, page_text)
    if issues:
        raise ValueError("Extracted profile contains evidence that could not be verified.")
    return profile


def _parse_experience(lines: list[tuple[int, str]]) -> list[Experience]:
    entries: list[Experience] = []
    date_positions = [(index, DATE_RANGE_RE.search(line)) for index, (_, line) in enumerate(lines)]
    date_positions = [(index, match) for index, match in date_positions if match]
    for range_index, (line_index, date_match) in enumerate(date_positions[:30]):
        page, date_line = lines[line_index]
        header = DATE_RANGE_RE.sub("", date_line).strip(" \t-|–—,•")
        if not header:
            for previous_index in range(line_index - 1, max(-1, line_index - 4), -1):
                previous_page, previous_line = lines[previous_index]
                if previous_page == page and not DATE_RANGE_RE.search(previous_line) and not BULLET_RE.match(previous_line):
                    header = previous_line.strip()
                    break
        if len(header) < 3:
            continue
        title, employer = _split_title_employer(header)
        if not title or not _has_quote(header):
            continue
        next_start = date_positions[range_index + 1][0] if range_index + 1 < len(date_positions) else min(len(lines), line_index + 12)
        achievements = [
            BULLET_RE.sub("", candidate).strip()
            for _, candidate in lines[line_index + 1:next_start]
            if BULLET_RE.match(candidate) and len(BULLET_RE.sub("", candidate).strip()) >= 8
        ][:8]
        start_text = date_match.group("start").strip()
        end_text = date_match.group("end").strip()
        is_current = end_text.casefold() in {"present", "current", "now"}
        entries.append(
            Experience(
                title=title[:200],
                employer=employer[:200] if employer else None,
                start_date=normalize_year_month(start_text),
                end_date=None if is_current else normalize_year_month(end_text),
                start_date_text=start_text,
                end_date_text=end_text,
                is_current=is_current,
                achievements=achievements,
                summary=" ".join(achievements)[:1200] or None,
                evidence=[
                    EvidenceQuote(
                        source_page=page,
                        evidence_quote=(
                            f"{header} {date_line}"
                            if header != DATE_RANGE_RE.sub("", date_line).strip(" \t-|–—,•")
                            else date_line
                        ),
                    )
                ],
            )
        )
    return entries


def _parse_education(lines: list[tuple[int, str]]) -> list[Education]:
    entries: list[Education] = []
    for index, (page, line) in enumerate(lines):
        date_match = DATE_RANGE_RE.search(line)
        if date_match:
            header = DATE_RANGE_RE.sub("", line).strip(" \t-|–—,•")
            previous = lines[index - 1][1] if index and lines[index - 1][0] == page else ""
            institution, degree = _split_institution_degree(header or previous, previous if header else "")
            evidence = f"{previous} {line}" if previous and header != previous else line
            if not institution or not _has_quote(evidence):
                continue
            start_text, end_text = date_match.group("start"), date_match.group("end")
            entries.append(
                Education(
                    institution=institution[:240],
                    degree=degree[:160] if degree else None,
                    start_date=normalize_year_month(start_text),
                    end_date=normalize_year_month(end_text),
                    start_date_text=start_text,
                    end_date_text=end_text,
                    evidence=[EvidenceQuote(source_page=page, evidence_quote=evidence)],
                )
            )
            continue
        if re.search(r"\b(university|college|institute|school)\b", line, re.IGNORECASE) and _has_quote(line):
            entries.append(
                Education(institution=line[:240], evidence=[EvidenceQuote(source_page=page, evidence_quote=line)])
            )
    return entries[:20]


def _parse_projects(lines: list[tuple[int, str]]) -> list[Project]:
    projects: list[Project] = []
    for page, line in lines:
        clean = BULLET_RE.sub("", line).strip()
        if len(clean) < 4 or len(clean) > 120 or DATE_RANGE_RE.search(clean) or not _has_quote(line):
            continue
        if clean.casefold().startswith(("responsible for", "worked on", "developed ", "built ")):
            continue
        name, *details = re.split(r"\s+[|–—:]\s+", clean, maxsplit=1)
        projects.append(
            Project(
                name=name[:160],
                summary=details[0][:1200] if details else None,
                evidence=[EvidenceQuote(source_page=page, evidence_quote=line)],
            )
        )
        if len(projects) >= 20:
            break
    return projects


def _split_title_employer(header: str) -> tuple[str, str | None]:
    pieces = [piece.strip() for piece in re.split(r"\s*(?:\||•|·)\s*|\s+at\s+", header, maxsplit=1, flags=re.IGNORECASE)]
    if len(pieces) == 1:
        return pieces[0], None
    return pieces[0], pieces[1] or None


def _split_institution_degree(primary: str, secondary: str) -> tuple[str, str | None]:
    combined = primary or secondary
    pieces = [piece.strip() for piece in re.split(r"\s*(?:\||•|·)\s*|\s+[–—-]\s+", combined, maxsplit=1)]
    if len(pieces) > 1:
        first, second = pieces
        if re.search(r"\b(university|college|institute|school)\b", first, re.IGNORECASE):
            return first, second
        return second, first
    if re.search(r"\b(university|college|institute|school)\b", combined, re.IGNORECASE):
        return combined, None
    return "", None


def _has_quote(value: str) -> bool:
    return len(" ".join(value.split())) >= 5
