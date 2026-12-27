"""Extract readable resume text and make section-aware embedding chunks."""

from dataclasses import dataclass
from io import BytesIO
import re
import zipfile

import pymupdf
from docx import Document


@dataclass(frozen=True)
class ResumeChunk:
    section: str
    text: str


SECTION_HEADINGS = {
    "summary": "summary",
    "professional summary": "summary",
    "executive summary": "summary",
    "profile": "summary",
    "professional profile": "summary",
    "about": "summary",
    "about me": "summary",
    "objective": "summary",
    "career objective": "summary",
    "experience": "experience",
    "work experience": "experience",
    "employment": "experience",
    "employment history": "experience",
    "work history": "experience",
    "career history": "experience",
    "professional experience": "experience",
    "relevant experience": "experience",
    "professional background": "experience",
    "skills": "skills",
    "technical skills": "skills",
    "core skills": "skills",
    "key skills": "skills",
    "tech stack": "skills",
    "technical stack": "skills",
    "technologies": "skills",
    "tools and technologies": "skills",
    "tools & technologies": "skills",
    "core competencies": "skills",
    "education": "education",
    "academic background": "education",
    "academic qualifications": "education",
    "projects": "projects",
    "key projects": "projects",
    "selected projects": "projects",
    "personal projects": "projects",
    "academic projects": "projects",
    "certifications": "certifications",
    "certificates": "certifications",
    "licenses & certifications": "certifications",
    "awards": "awards",
    "honors": "awards",
    "honors & awards": "awards",
    "honors and awards": "awards",
    "achievements": "awards",
    "achievements & awards": "awards",
    "achievements and awards": "awards",
    "awards & achievements": "awards",
    "awards and achievements": "awards",
    "accomplishments": "awards",
}
HEADING_RE = re.compile(r"^[\s#*\-:|]{0,4}([A-Za-z][A-Za-z &/]{1,48})[\s#*\-:|]{0,4}$")


def extract_resume_pages(content: bytes, suffix: str) -> dict[int, str]:
    if suffix == ".pdf":
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            pages: dict[int, str] = {}
            for index, page in enumerate(pdf, start=1):
                page_text = page.get_text("text").strip()
                if len(page_text) < 20:
                    text_page = page.get_textpage_ocr(language="eng", dpi=300, full=True)
                    ocr_text = page.get_text("text", textpage=text_page).strip()
                    if ocr_text:
                        page_text = ocr_text
                if page_text:
                    pages[index] = page_text
    elif suffix == ".docx":
        document = Document(BytesIO(content))
        paragraphs = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
        for table in document.tables:
            paragraphs.extend(
                " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                for row in table.rows
            )
        pages = {1: "\n".join(paragraphs)}
    else:
        raise ValueError("Unsupported resume format.")
    pages = {
        page: "\n".join(line.strip() for line in text.splitlines()).strip()
        for page, text in pages.items()
    }
    if not any(text for text in pages.values()):
        raise ValueError("No readable text found in the resume, including after OCR.")
    return pages


def extract_resume_text(content: bytes, suffix: str) -> str:
    """Compatibility helper for callers that only need the full text."""
    return "\n\n".join(extract_resume_pages(content, suffix).values())


def redact_pii(text: str, known_identifiers: list[str]) -> str:
    """Mask common contact details and the account holder's known identifiers."""
    for identifier in sorted({value.strip() for value in known_identifiers if value and value.strip()}, key=len, reverse=True):
        text = re.sub(re.escape(identifier), "[REDACTED]", text, flags=re.IGNORECASE)
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[EMAIL]", text)

    def mask_phone(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group())
        return "[PHONE]" if 9 <= len(digits) <= 15 else match.group()

    text = re.sub(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)", mask_phone, text)
    scrubbed_lines = []
    for line in text.splitlines():
        if re.search(r"\b(address|location|date of birth|birth date|dob|gender|age)\b\s*[:\-]", line, re.IGNORECASE):
            continue
        scrubbed_lines.append(line)
    return "\n".join(scrubbed_lines)


def section_chunks(text: str, max_chars: int = 3500) -> list[ResumeChunk]:
    sections: list[ResumeChunk] = []
    section_name = "general"
    buffer: list[str] = []

    def flush() -> None:
        joined = "\n".join(buffer).strip()
        if not joined:
            return
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", joined) if part.strip()]
        current: list[str] = []
        for paragraph in paragraphs:
            while len(paragraph) > max_chars:
                if current:
                    sections.append(ResumeChunk(section_name, "\n\n".join(current)))
                    current = []
                sections.append(ResumeChunk(section_name, paragraph[:max_chars]))
                paragraph = paragraph[max_chars:]
            candidate = "\n\n".join([*current, paragraph])
            if len(candidate) > max_chars and current:
                sections.append(ResumeChunk(section_name, "\n\n".join(current)))
                current = [paragraph]
            else:
                current.append(paragraph)
        if current:
            sections.append(ResumeChunk(section_name, "\n\n".join(current)))

    for line in text.splitlines():
        match = HEADING_RE.match(line)
        heading = match.group(1).strip().casefold() if match else ""
        canonical = SECTION_HEADINGS.get(heading)
        if canonical:
            flush()
            buffer.clear()
            section_name = canonical
        elif line.strip():
            buffer.append(line)
        elif buffer and buffer[-1] != "":
            buffer.append("")
    flush()
    return sections


def extract_resume_links(content: bytes, suffix: str) -> list[str]:
    """Extract embedded hyperlinks (e.g. LinkedIn, GitHub) from PDF files."""
    links: list[str] = []
    if suffix != ".pdf":
        return links
    try:
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            for page in pdf:
                for link in page.get_links():
                    uri = str(link.get("uri") or "").strip()
                    if uri.startswith(("http://", "https://")) and uri not in links:
                        links.append(uri)
    except Exception:
        return links
    return links


def extract_contact_info(
    raw_pages: dict[int, str],
    links: list[str] | None = None,
) -> dict[str, str | None]:
    """Locally extract contact details from raw page 1 without sending PII to any LLM."""
    first_page = raw_pages.get(1) or next(iter(raw_pages.values()), "")
    lines = [line.strip() for line in first_page.splitlines() if line.strip()]
    header_lines: list[str] = []
    for line in lines[:12]:
        match = HEADING_RE.match(line)
        heading = match.group(1).strip().casefold() if match else ""
        if heading in SECTION_HEADINGS:
            break
        header_lines.append(line)

    header_blob = "\n".join(header_lines)
    email_match = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", header_blob)
    email = email_match.group(0) if email_match else None

    phone = None
    for match in re.finditer(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)", header_blob):
        digits = re.sub(r"\D", "", match.group(0))
        if 9 <= len(digits) <= 15:
            phone = match.group(0).strip()
            break

    all_urls = list(links or [])
    for match in re.finditer(r"(?:https?://)?(?:www\.)?(?:linkedin|github)\.com/[^\s|•,]+", header_blob, re.IGNORECASE):
        url = match.group(0).strip().rstrip(".")
        if not url.startswith(("http://", "https://")):
            url = f"https://{url}"
        if url not in all_urls:
            all_urls.append(url)

    linkedin_url = next((u for u in all_urls if "linkedin.com/" in u.casefold()), None)
    github_url = next((u for u in all_urls if "github.com/" in u.casefold() and "/in/" not in u.casefold()), None)
    # Prefer a profile-level GitHub URL over a project repo URL when available.
    profile_gh = next(
        (u for u in all_urls if re.fullmatch(r"https?://(?:www\.)?github\.com/[^/?#]+/?", u, re.IGNORECASE)),
        None,
    )
    if profile_gh:
        github_url = profile_gh

    full_name = None
    headline = None
    location = None
    for line in header_lines:
        # Handle "Location | email | phone" single-line headers cleanly.
        if "|" in line and ("@" in line or (phone and phone in line)):
            for part in (p.strip() for p in line.split("|")):
                if not part or "@" in part or (phone and phone in part):
                    continue
                if re.search(r"linkedin|github", part, re.IGNORECASE):
                    continue
                if not location and "," in part and len(part) <= 60:
                    location = part
            continue
        if "@" in line or (phone and phone in line) or re.search(r"linkedin|github", line, re.IGNORECASE):
            continue
        if re.search(r"^\s*(location|address)\s*[:\-]", line, re.IGNORECASE):
            location = re.sub(r"^\s*(location|address)\s*[:\-]\s*", "", line, flags=re.IGNORECASE).strip() or location
            continue
        if not full_name and len(line.split()) <= 5 and not any(ch.isdigit() for ch in line) and "|" not in line:
            full_name = line
            continue
        if not headline and ("|" in line or re.search(r"\b(engineer|developer|architect|designer|analyst|scientist|manager|intern|student)\b", line, re.IGNORECASE)):
            headline = line[:160]
            continue
        if not location and "," in line and len(line) <= 60 and not any(ch.isdigit() for ch in line):
            location = line

    return {
        "full_name": full_name,
        "headline": headline,
        "email": email,
        "phone": phone,
        "location": location,
        "linkedin_url": linkedin_url,
        "github_url": github_url,
    }


def validate_docx(content: bytes) -> bool:
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            names = set(archive.namelist())
        return "[Content_Types].xml" in names and "word/document.xml" in names
    except zipfile.BadZipFile:
        return False
