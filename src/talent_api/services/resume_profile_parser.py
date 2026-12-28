"""Rules-based v2 extraction into the validated resume profile schema.

Handles multi-line role headers (title / employer / location / date), wrapped
bullet lines, category-prefixed skills, short single-line skills, multi-line
project descriptions, and deduplicated education entries while keeping every
claim backed by an exact source quote.
"""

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
BULLET_RE = re.compile(r"^\s*(?:[•●▪◦*-]|\d+[.)])\s+")
URL_RE = re.compile(r"^https?://\S+$|^www\.\S+$", re.IGNORECASE)
LOCATION_RE = re.compile(
    r"^(?:remote|hybrid|on[- ]?site|"
    r"[A-Za-z][A-Za-z .'-]{1,35},\s*[A-Za-z][A-Za-z .'-]{1,35}"
    r"(?:,\s*[A-Za-z]{2,30})?)$",
    re.IGNORECASE,
)
INSTITUTION_RE = re.compile(
    r"\b(university|universitiy|college|institute|school|academy|polytechnic)\b",
    re.IGNORECASE,
)
DEGREE_RE = re.compile(
    r"\b(b\.?\s?tech|m\.?\s?tech|b\.?\s?e\.?|m\.?\s?e\.?|b\.?\s?sc|m\.?\s?sc|"
    r"bachelor|master|ph\.?\s?d|doctorate|diploma|bca|mca|bba|mba|b\.?\s?a\.?|m\.?\s?a\.?)\b",
    re.IGNORECASE,
)
TRAILING_WRAP_WORDS = {
    "a", "an", "the", "and", "or", "by", "to", "of", "in", "on", "for", "with",
    "via", "using", "from", "into", "through", "connecting", "supporting",
    "including", "across", "between", "within", "that", "which", "who",
}
NON_SKILL_NOISE = {"languages", "frameworks", "cloud", "devops", "databases", "tools", "technologies"}
SHORT_CITY_ONLY_RE = re.compile(r"^[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?$")
ACTION_VERB_START_RE = re.compile(
    r"^(?:built|created|designed|developed|implemented|integrated|led|managed|"
    r"optimized|reduced|spearheaded|automated|maintained|performed|generated|"
    r"debugged|worked|collaborated|deployed|configured|engineered|migrated|enhanced)\b",
    re.IGNORECASE,
)
COMPANY_HINT_RE = re.compile(
    r"\b(inc\.?|ltd\.?|llc|pvt\.?|corp\.?|corporation|technologies|labs?|"
    r"systems?|solutions?|software|ministry|group|studio|bank|consulting|services|ai)\b",
    re.IGNORECASE,
)
ROLE_HINT_RE = re.compile(
    r"\b(engineer|developer|intern|internship|lead|architect|manager|analyst|"
    r"scientist|designer|consultant|specialist|administrator|trainee|associate|"
    r"director|head|officer|researcher|sde|swe)\b",
    re.IGNORECASE,
)


def parse_resume_profile(page_text: dict[int, str]) -> ResumeProfile:
    """Extract only claims with a source quote that can be checked against the resume."""
    sections: dict[str, list[tuple[int, str]]] = {"general": []}
    section = "general"
    for page_number, text in page_text.items():
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            match = HEADING_RE.match(stripped)
            heading = match.group(1).strip().casefold() if match else ""
            canonical = SECTION_HEADINGS.get(heading)
            if canonical:
                section = canonical
                sections.setdefault(section, [])
            else:
                sections.setdefault(section, []).append((page_number, stripped))

    summary_lines = [line for _, line in sections.get("summary", [])]
    summary = " ".join(summary_lines).strip()[:2400] or None

    skills = _parse_skills(sections.get("skills", []))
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
        raise ValueError(f"Extracted profile contains unverified evidence ({len(issues)} issues).")
    return profile


def _parse_skills(lines: list[tuple[int, str]]) -> list[Skill]:
    skills: list[Skill] = []
    seen_skills: set[str] = set()
    for index, (page, line) in enumerate(lines):
        if len(line) > 600:
            continue
        raw_body = BULLET_RE.sub("", line).strip()
        cleaned_line = re.sub(
            r"^[A-Za-z][A-Za-z0-9 &/()\-]{1,35}:\s*",
            "",
            raw_body,
        )
        # If the whole line is a short skill like "git" or "Jira", borrow a contiguous
        # neighboring line on the same page so EvidenceQuote(min_length=5) succeeds.
        quote = line
        if len(" ".join(quote.split())) < 5:
            if index + 1 < len(lines) and lines[index + 1][0] == page:
                quote = f"{line} {lines[index + 1][1]}"
            elif index > 0 and lines[index - 1][0] == page:
                quote = f"{lines[index - 1][1]} {line}"
        if not _has_quote(quote):
            continue

        # Support category-labeled skill lines and keep delimiters consistent.
        candidates = re.split(r"[,;|•\u2022\t]+", cleaned_line)
        for candidate in candidates:
            candidate = candidate.strip(" .:-")
            # Strip trailing leftover category prefix if multiple categories appear on one line.
            if ":" in candidate and len(candidate.split(":", 1)[0]) <= 28:
                candidate = candidate.split(":", 1)[1].strip(" .:-")
            key = re.sub(r"[^a-z0-9+#.]", "", candidate.casefold())
            if (
                len(candidate) < 2
                or len(candidate) > 80
                or key in seen_skills
                or candidate.casefold() in NON_SKILL_NOISE
            ):
                continue
            seen_skills.add(key)
            skills.append(
                Skill(
                    raw_name=candidate,
                    confidence=0.8,
                    evidence=[EvidenceQuote(source_page=page, evidence_quote=quote)],
                )
            )
            if len(skills) >= 80:
                return skills
    return skills


def _parse_experience(lines: list[tuple[int, str]]) -> list[Experience]:
    entries: list[Experience] = []
    date_positions = [(index, DATE_RANGE_RE.search(line)) for index, (_, line) in enumerate(lines)]
    date_positions = [(index, match) for index, match in date_positions if match]

    for range_index, (line_index, date_match) in enumerate(date_positions[:30]):
        page, date_line = lines[line_index]
        inline_text = DATE_RANGE_RE.sub("", date_line).strip(" \t-|–—•,")
        location: str | None = None
        header_lines: list[tuple[int, str]] = []

        if inline_text:
            if _looks_like_location(inline_text):
                location = inline_text
            else:
                header_lines.append((line_index, inline_text))

        # Walk back up to 3 lines on the same page to gather role title / employer / location
        # (stops at bullets, prior date lines, or clear sentence lines).
        prev_bound = date_positions[range_index - 1][0] if range_index > 0 else -1
        back_candidates: list[tuple[int, str]] = []
        for previous_index in range(line_index - 1, max(prev_bound, line_index - 4), -1):
            previous_page, previous_line = lines[previous_index]
            if previous_page != page:
                break
            if DATE_RANGE_RE.search(previous_line) or BULLET_RE.match(previous_line):
                break
            if _looks_like_body_sentence(previous_line):
                break
            if len(previous_line) > 120:
                break
            back_candidates.append((previous_index, previous_line.strip()))
        back_candidates.reverse()

        title: str | None = None
        employer: str | None = None
        evidence_start = line_index

        if back_candidates:
            # Separate trailing location line if not already found inline.
            if not location and len(back_candidates) >= 2 and _looks_like_location(back_candidates[-1][1]):
                location = back_candidates[-1][1]
                evidence_start = min(evidence_start, back_candidates[-1][0])
                back_candidates = back_candidates[:-1]

            if len(back_candidates) == 1:
                text_only = back_candidates[0][1]
                evidence_start = min(evidence_start, back_candidates[0][0])
                if header_lines and not _looks_like_location(header_lines[0][1]):
                    title, employer = _assign_title_and_employer(text_only, header_lines[0][1])
                else:
                    title, employer = _split_title_employer(text_only)
            elif len(back_candidates) >= 2:
                # Most common 2-line header layouts: Title / Employer OR Employer / Title
                evidence_start = min(evidence_start, back_candidates[-2][0])
                first_line = back_candidates[-2][1]
                second_line = back_candidates[-1][1]
                title, employer = _assign_title_and_employer(first_line, second_line)
        elif header_lines:
            title, employer = _split_title_employer(header_lines[0][1])

        if not title and location and not employer:
            # Last resort: avoid crashing, keep location rather than dropping a role.
            title = location
            location = None
        if not title or len(title) < 2:
            continue

        # Build contiguous verbatim evidence quote spanning header through date line.
        evidence_slice = [
            entry_line for p, entry_line in lines[evidence_start : line_index + 1] if p == page
        ]
        evidence_quote = " ".join(evidence_slice) if evidence_slice else date_line
        if not _has_quote(evidence_quote):
            continue

        next_date_index = (
            date_positions[range_index + 1][0]
            if range_index + 1 < len(date_positions)
            else len(lines)
        )
        # Exclude the next role's header lines (up to 2-3 short non-bullet lines before next date).
        next_body_end = _body_end_before_next_role(lines, line_index + 1, next_date_index, page)

        body_start = line_index + 1
        # Capture standalone location line directly after the date line (e.g., "Gurgaon").
        if (
            not location
            and body_start < next_body_end
            and lines[body_start][0] == page
            and _looks_like_location_or_city(lines[body_start][1])
        ):
            location = lines[body_start][1].strip(" ,")
            body_start += 1

        achievements = _extract_achievements(lines[body_start:next_body_end])

        start_text = date_match.group("start").strip()
        end_text = date_match.group("end").strip()
        is_current = end_text.casefold() in {"present", "current", "now"}
        entries.append(
            Experience(
                title=title[:200],
                employer=employer[:200] if employer else None,
                location=location[:120] if location else None,
                start_date=normalize_year_month(start_text),
                end_date=None if is_current else normalize_year_month(end_text),
                start_date_text=start_text,
                end_date_text=end_text,
                is_current=is_current,
                achievements=achievements,
                summary=None,
                evidence=[EvidenceQuote(source_page=page, evidence_quote=evidence_quote)],
            )
        )
    return entries


def _body_end_before_next_role(
    lines: list[tuple[int, str]],
    body_start: int,
    next_date_index: int,
    current_page: int,
) -> int:
    if next_date_index >= len(lines):
        return min(next_date_index, body_start + 28)
    end = next_date_index
    # Walk back over up to 3 lines that belong to the NEXT role's header (title/employer/location).
    trimmed = 0
    while end > body_start and trimmed < 3:
        candidate_page, candidate_text = lines[end - 1]
        if candidate_page != lines[next_date_index][0] and candidate_page == current_page:
            break
        if BULLET_RE.match(candidate_text) or _looks_like_body_sentence(candidate_text):
            break
        if len(candidate_text) > 100:
            break
        end -= 1
        trimmed += 1
    return end


def _extract_achievements(body_lines: list[tuple[int, str]]) -> list[str]:
    has_bullets = any(BULLET_RE.match(line) for _, line in body_lines)
    achievements: list[str] = []

    if has_bullets:
        for _, line in body_lines:
            if BULLET_RE.match(line):
                cleaned = BULLET_RE.sub("", line).strip()
                if cleaned:
                    achievements.append(cleaned)
            elif achievements:
                # Join wrapped continuation line onto the previous bullet!
                prev = achievements[-1]
                if _is_continuation_line(prev, line):
                    achievements[-1] = _join_wrapped_lines(prev, line)
                elif len(line) >= 12:
                    achievements.append(line.strip())
    else:
        for _, line in body_lines:
            clean = line.strip()
            if len(clean) < 10 or clean.casefold() in {"achievements/tasks", "responsibilities"}:
                continue
            if achievements and _is_continuation_line(achievements[-1], clean) and not ACTION_VERB_START_RE.match(clean):
                achievements[-1] = _join_wrapped_lines(achievements[-1], clean)
            else:
                achievements.append(clean)

    return [item for item in achievements if len(item) >= 8][:10]


def _parse_education(lines: list[tuple[int, str]]) -> list[Education]:
    entries: list[Education] = []
    used_indices: set[int] = set()
    for index, (page, line) in enumerate(lines):
        if index in used_indices:
            continue
        date_match = DATE_RANGE_RE.search(line)
        if not date_match:
            continue
        inline = DATE_RANGE_RE.sub("", line).strip(" \t-|–—•,")
        back_lines: list[tuple[int, str]] = []
        for prev_idx in range(index - 1, max(-1, index - 3), -1):
            if prev_idx in used_indices or lines[prev_idx][0] != page:
                break
            if DATE_RANGE_RE.search(lines[prev_idx][1]):
                break
            back_lines.append((prev_idx, lines[prev_idx][1].strip()))
        back_lines.reverse()

        institution: str | None = None
        degree: str | None = None
        evidence_parts: list[str] = []

        if inline:
            inst, deg = _split_institution_degree(inline)
            institution = inst or None
            degree = deg
        for prev_idx, prev_text in back_lines:
            if not institution and INSTITUTION_RE.search(prev_text):
                inst, deg = _split_institution_degree(prev_text)
                institution = inst or prev_text
                if not degree and deg:
                    degree = deg
                evidence_parts.append(prev_text)
                used_indices.add(prev_idx)
            elif not degree and DEGREE_RE.search(prev_text):
                degree = prev_text
                evidence_parts.append(prev_text)
                used_indices.add(prev_idx)

        if not institution and back_lines:
            last_idx, last_text = back_lines[-1]
            institution, deg = _split_institution_degree(last_text)
            if not degree:
                degree = deg
            if last_idx not in used_indices:
                evidence_parts.append(last_text)
                used_indices.add(last_idx)

        if not institution:
            continue

        evidence_parts.append(line)
        evidence_quote = " ".join(evidence_parts)
        if not _has_quote(evidence_quote):
            continue

        # Replace an earlier undated duplicate entry if this dated entry consumed its line.
        if (
            entries
            and entries[-1].institution.casefold() == institution.casefold()
            and not entries[-1].start_date_text
            and not entries[-1].end_date_text
        ):
            entries.pop()

        start_text = date_match.group("start").strip()
        end_text = date_match.group("end").strip()
        entries.append(
            Education(
                institution=institution[:240],
                degree=degree[:160] if degree else None,
                start_date=normalize_year_month(start_text),
                end_date=normalize_year_month(end_text),
                start_date_text=start_text,
                end_date_text=end_text,
                evidence=[EvidenceQuote(source_page=page, evidence_quote=evidence_quote)],
            )
        )
        used_indices.add(index)

    # Catch standalone undated education entries if no dated entry referenced them.
    for index, (page, line) in enumerate(lines):
        if index in used_indices:
            continue
        if INSTITUTION_RE.search(line) and _has_quote(line):
            inst, deg = _split_institution_degree(line)
            if not inst:
                continue
            if any(
                existing.institution.casefold() == inst.casefold()
                for existing in entries
            ):
                continue
            entries.append(
                Education(
                    institution=inst[:240],
                    degree=deg[:160] if deg else None,
                    evidence=[EvidenceQuote(source_page=page, evidence_quote=line)],
                )
            )
    return entries[:10]


def _parse_projects(lines: list[tuple[int, str]]) -> list[Project]:
    """Group multi-line project descriptions and URLs under their project title."""
    projects: list[Project] = []
    current_name: str | None = None
    current_page = 1
    current_desc: list[str] = []
    current_evidence: list[str] = []
    saw_url = False

    def flush() -> None:
        if not current_name:
            return
        quote = " ".join(current_evidence)
        if not _has_quote(quote):
            return
        summary_text = " ".join(current_desc).strip()[:1200] or None
        projects.append(
            Project(
                name=current_name[:160],
                summary=summary_text,
                evidence=[EvidenceQuote(source_page=current_page, evidence_quote=quote)],
            )
        )

    for page, raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        clean = BULLET_RE.sub("", line).strip()
        if URL_RE.match(clean) or clean.startswith(("http://", "https://", "github.com/")):
            if current_name:
                current_evidence.append(raw_line)
                saw_url = True
            continue
        # Wrapped second line of a URL (e.g. "App/tree/new_update" or "prediction")
        if saw_url and current_name and ("/" in clean or (" " not in clean and len(clean) <= 30 and clean.islower())):
            if page == current_page:
                current_evidence.append(raw_line)
            continue

        # Continuation/description lines attach to the active project instead of
        # spawning bogus projects for wrapped sentences.
        if (
            current_name
            and not saw_url
            and _looks_like_project_description(clean, raw_line, current_desc)
        ):
            if current_desc and _is_continuation_line(current_desc[-1], clean):
                current_desc[-1] = _join_wrapped_lines(current_desc[-1], clean)
            else:
                current_desc.append(clean)
            if page == current_page:
                current_evidence.append(raw_line)
            continue

        if _looks_like_project_title(clean):
            flush()
            if len(projects) >= 12:
                current_name = None
                break
            name, *details = re.split(r"\s+[|–—:]\s+", clean, maxsplit=1)
            current_name = name.strip()
            current_page = page
            current_desc = [details[0].strip()] if details and details[0].strip() else []
            current_evidence = [raw_line]
            saw_url = False
        elif current_name:
            current_desc.append(clean)
            if page == current_page:
                current_evidence.append(raw_line)
            saw_url = False

    flush()
    return projects[:12]


def _assign_title_and_employer(first: str, second: str) -> tuple[str, str | None]:
    first_is_role = bool(ROLE_HINT_RE.search(first))
    second_is_role = bool(ROLE_HINT_RE.search(second))
    first_is_company = bool(COMPANY_HINT_RE.search(first))
    second_is_company = bool(COMPANY_HINT_RE.search(second))

    if second_is_role and not first_is_role:
        return second, first
    if first_is_company and not second_is_company and not first_is_role:
        return second, first
    # Default: "Title" line followed by "Employer" line
    return first, second


def _split_title_employer(header: str) -> tuple[str, str | None]:
    pieces = [
        piece.strip()
        for piece in re.split(r"\s*(?:\||•|·)\s*|\s+at\s+", header, maxsplit=1, flags=re.IGNORECASE)
    ]
    if len(pieces) == 1:
        return pieces[0], None
    return pieces[0], pieces[1] or None


def _split_institution_degree(text: str) -> tuple[str, str | None]:
    pieces = [
        piece.strip()
        for piece in re.split(r"\s*(?:\||•|·)\s*|\s+[–—-]\s+", text, maxsplit=1)
    ]
    if len(pieces) > 1:
        first, second = pieces
        if INSTITUTION_RE.search(first):
            return first, second
        if INSTITUTION_RE.search(second):
            return second, first
        if DEGREE_RE.search(first):
            return second, first
        return first, second
    if INSTITUTION_RE.search(text):
        return text, None
    return text, None


def _looks_like_location(value: str) -> bool:
    clean = value.strip(" ,|–—-")
    if not clean or len(clean) > 55:
        return False
    if ROLE_HINT_RE.search(clean) or INSTITUTION_RE.search(clean):
        return False
    return bool(LOCATION_RE.fullmatch(clean))


def _looks_like_location_or_city(value: str) -> bool:
    clean = value.strip(" ,|–—-")
    if _looks_like_location(clean):
        return True
    if not clean or len(clean) > 28 or ROLE_HINT_RE.search(clean) or ACTION_VERB_START_RE.match(clean):
        return False
    return bool(SHORT_CITY_ONLY_RE.fullmatch(clean))


def _looks_like_body_sentence(line: str) -> bool:
    clean = line.strip()
    if len(clean) > 95:
        return True
    if clean.endswith(".") and len(clean.split()) >= 5:
        return True
    if ACTION_VERB_START_RE.match(clean) and len(clean.split()) >= 5:
        return True
    return False


def _is_continuation_line(previous: str, current: str) -> bool:
    prev = previous.strip()
    curr = current.strip()
    if not prev or not curr:
        return False
    if prev.endswith((".", "!", "?")):
        return False
    last_word = re.sub(r"[^a-z]", "", prev.split()[-1].casefold())
    if last_word in TRAILING_WRAP_WORDS:
        return True
    if curr[0].islower() or curr[0] in ",.;:)":
        return True
    if prev.endswith((",", "-", "–", "—", "/", ":")):
        return True
    # Only treat a long prior line as wrapping if the next line starts lowercase or
    # looks like a sentence fragment (e.g. "MP4s via FFmpeg..."), not a new heading.
    if (
        len(prev) >= 60
        and not ACTION_VERB_START_RE.match(curr)
        and (curr[0].islower() or bool(re.match(r"^(?:[A-Z0-9]{2,}s?\s+\w+)", curr)))
    ):
        return True
    return False


def _join_wrapped_lines(previous: str, current: str) -> str:
    prev = previous.rstrip()
    curr = current.lstrip()
    if prev.endswith("-") and len(prev) > 2 and prev[-2].isalpha():
        return f"{prev}{curr}"
    return f"{prev} {curr}"


def _looks_like_project_title(clean: str) -> bool:
    if len(clean) < 3 or len(clean) > 64:
        return False
    if clean.endswith(".") or clean.startswith(","):
        return False
    if len(clean.split()) > 8:
        return False
    if ACTION_VERB_START_RE.match(clean):
        return False
    return True


def _looks_like_project_description(clean: str, raw_line: str, current_desc: list[str]) -> bool:
    if BULLET_RE.match(raw_line):
        return True
    if clean.startswith(",") or clean.endswith("."):
        return True
    if len(clean) > 60 or len(clean.split()) > 7:
        return True
    if ACTION_VERB_START_RE.match(clean):
        return True
    if current_desc and _is_continuation_line(current_desc[-1], clean):
        return True
    if re.search(r"[,;/()]", clean) and len(clean.split()) >= 3:
        return True
    if not current_desc and re.search(r"\b(pipeline|app|web|platform|tool|system|using|with|for)\b", clean, re.IGNORECASE):
        return True
    return False


def _has_quote(value: str) -> bool:
    return len(" ".join(value.split())) >= 5
