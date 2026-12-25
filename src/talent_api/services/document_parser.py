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
    "objective": "summary",
    "experience": "experience",
    "work experience": "experience",
    "employment": "experience",
    "work history": "experience",
    "career history": "experience",
    "professional experience": "experience",
    "skills": "skills",
    "technical skills": "skills",
    "core competencies": "skills",
    "education": "education",
    "academic background": "education",
    "projects": "projects",
    "certifications": "certifications",
    "awards": "awards",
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


def validate_docx(content: bytes) -> bool:
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            names = set(archive.namelist())
        return "[Content_Types].xml" in names and "word/document.xml" in names
    except zipfile.BadZipFile:
        return False
