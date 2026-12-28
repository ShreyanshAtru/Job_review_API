"""Create a classic serif, LaTeX-style DOCX copy and matching preview data.

Matches the user's ideal resume layout:
- Centered header: Name, headline, "Location | email | phone", "LinkedIn | GitHub"
- Black bottom-ruled section headings: Summary, Experience, Projects, Education, Skills
- Borderless 2-column rows for right-aligned Location / Dates
- Categorized bullet list for Skills (e.g., Languages: Python, JavaScript, ...)
"""

from collections import OrderedDict
from io import BytesIO

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


FONT_NAME = "Georgia"
COLOR_BLACK = RGBColor(0x00, 0x00, 0x00)
COLOR_TEXT = RGBColor(0x11, 0x11, 0x11)
BORDER_COLOR_HEX = "000000"


def build_tailored_resume_data(
    profile: dict,
    full_name: str,
    email: str,
    prioritized_skills: list[str],
    confirmed_skills: list[str],
    job_title: str = "",
    custom_summary: str | None = None,
    contact: dict | None = None,
) -> dict:
    """Return normalized, deduplicated content matching both preview and DOCX export."""
    merged_contact = dict(profile.get("contact") or {})
    if contact:
        for key, value in contact.items():
            if value and not merged_contact.get(key):
                merged_contact[key] = value

    display_name = (merged_contact.get("full_name") or full_name or "Resume").strip()
    headline = (merged_contact.get("headline") or "").strip() or (
        " ".join(job_title.split())[:120] or None
    )
    resolved_location = (merged_contact.get("location") or "").strip() or None
    resolved_email = (merged_contact.get("email") or email or "").strip() or None
    resolved_phone = (merged_contact.get("phone") or "").strip() or None
    linkedin_url = _safe_http_url(merged_contact.get("linkedin_url"))
    github_url = _safe_http_url(merged_contact.get("github_url"))

    contact_parts = [part for part in (resolved_location, resolved_email, resolved_phone) if part]
    links = []
    if linkedin_url:
        links.append({"label": "LinkedIn", "url": linkedin_url})
    if github_url:
        links.append({"label": "GitHub", "url": github_url})

    skills = list(profile.get("skills") or [])
    priority = {value.casefold() for value in prioritized_skills if value}

    def _skill_key(raw: str) -> str:
        return raw.strip().casefold()

    grouped: OrderedDict[str, list[str]] = OrderedDict()
    flat_prioritized: list[str] = []
    flat_other: list[str] = []
    seen_skills: set[str] = set()
    has_categories = False

    for item in skills:
        raw = str(item.get("raw_name") or "").strip()
        category = str(item.get("category") or "").strip() or None
        if ":" in raw and len(raw.split(":", 1)[0]) <= 32:
            prefix, rest = raw.split(":", 1)
            if not category:
                category = prefix.strip()
            raw = rest.strip()
        canon = str(item.get("canonical_name") or raw).strip()
        if ":" in canon and len(canon.split(":", 1)[0]) <= 32:
            canon = canon.split(":", 1)[1].strip()
        if not raw:
            continue
        dedupe = raw.casefold()
        if dedupe in seen_skills:
            continue
        seen_skills.add(dedupe)

        is_priority = _skill_key(canon) in priority or dedupe in priority
        if category:
            has_categories = True
            bucket = grouped.setdefault(category, [])
            if is_priority:
                bucket.insert(0, raw)
            else:
                bucket.append(raw)
        if is_priority:
            flat_prioritized.append(raw)
        else:
            flat_other.append(raw)

    confirmed_clean: list[str] = []
    for value in confirmed_skills:
        clean = " ".join(value.split())[:80]
        key = clean.casefold()
        if clean and key not in seen_skills:
            seen_skills.add(key)
            confirmed_clean.append(clean)
            flat_other.append(clean)

    skill_groups: list[dict] = []
    if has_categories:
        for cat_name, items in grouped.items():
            skill_groups.append({"category": cat_name, "items": items})
        if confirmed_clean:
            skill_groups.append({"category": "Additional", "items": confirmed_clean})
    ordered_skills = [*flat_prioritized, *flat_other]

    experience_items = []
    for role in profile.get("experience") or []:
        achievements = [
            " ".join(str(item).split())
            for item in (role.get("achievements") or [])
            if str(item).strip()
        ]
        summary = " ".join(str(role.get("summary") or "").split()) or None
        if summary and achievements and _normalize_compare(summary) == _normalize_compare(" ".join(achievements)):
            summary = None
        experience_items.append(
            {
                "title": (role.get("title") or "").strip() or "Experience",
                "employer": (role.get("employer") or "").strip() or None,
                "location": (role.get("location") or "").strip() or None,
                "dates": _date_range(
                    role.get("start_date_text") or role.get("start_date"),
                    role.get("end_date_text") or role.get("end_date"),
                    bool(role.get("is_current")),
                ),
                "summary": summary,
                "achievements": achievements,
            }
        )

    project_items = []
    for item in profile.get("projects") or []:
        project_skills = [str(s).strip() for s in (item.get("skills") or []) if str(s).strip()]
        achievements = [
            " ".join(str(b).split())
            for b in (item.get("achievements") or [])
            if str(b).strip()
        ]
        project_items.append(
            {
                "name": (item.get("name") or "").strip() or "Project",
                "subtitle": (item.get("subtitle") or "").strip() or None,
                "summary": " ".join(str(item.get("summary") or "").split()) or None,
                "achievements": achievements,
                "url": _safe_http_url(item.get("url")),
                "skills": project_skills,
            }
        )

    education_items = []
    edu_by_key: dict[tuple[str, str], dict] = {}
    for item in profile.get("education") or []:
        degree_parts = [
            str(part).strip()
            for part in (item.get("degree"), item.get("field_of_study"))
            if part and str(part).strip()
        ]
        degree = (
            " in ".join(degree_parts)
            if len(degree_parts) == 2
            else (degree_parts[0] if degree_parts else None)
        )
        institution = (item.get("institution") or "").strip() or None
        dates = _date_range(
            item.get("start_date_text") or item.get("start_date"),
            item.get("end_date_text") or item.get("end_date"),
        )
        entry = {"degree": degree, "institution": institution, "dates": dates}
        key = ((institution or "").casefold(), (degree or "").casefold())
        existing = edu_by_key.get(key)
        if existing is not None:
            if not existing["dates"] and dates:
                existing["dates"] = dates
            continue
        edu_by_key[key] = entry
        education_items.append(entry)

    return {
        "full_name": display_name,
        "headline": headline,
        "contact_line": " | ".join(contact_parts),
        "links": links,
        "summary": " ".join(str(custom_summary if custom_summary else (profile.get("professional_summary") or "")).split()) or None,
        "skills": ordered_skills,
        "skill_groups": skill_groups,
        "experience": experience_items,
        "projects": project_items,
        "education": education_items,
    }


def build_tailored_resume_docx(
    profile: dict,
    full_name: str,
    email: str,
    prioritized_skills: list[str],
    confirmed_skills: list[str],
    job_title: str = "",
    custom_summary: str | None = None,
    contact: dict | None = None,
) -> bytes:
    data = build_tailored_resume_data(
        profile,
        full_name,
        email,
        prioritized_skills,
        confirmed_skills,
        job_title=job_title,
        custom_summary=custom_summary,
        contact=contact,
    )

    document = Document()
    document.core_properties.title = (
        f"{data['full_name']} - Resume" if data["full_name"] else "Tailored resume"
    )

    for section in document.sections:
        section.top_margin = Inches(0.5)
        section.bottom_margin = Inches(0.5)
        section.left_margin = Inches(0.55)
        section.right_margin = Inches(0.55)

    normal_style = document.styles["Normal"]
    normal_style.font.name = FONT_NAME
    normal_style.font.size = Pt(9.5)
    normal_style.font.color.rgb = COLOR_TEXT
    normal_style.paragraph_format.space_before = Pt(0)
    normal_style.paragraph_format.space_after = Pt(1.5)

    # Centered classic header
    name_p = document.add_paragraph()
    name_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    name_p.paragraph_format.space_after = Pt(2)
    name_run = name_p.add_run(data["full_name"])
    name_run.bold = True
    name_run.font.name = FONT_NAME
    name_run.font.size = Pt(20)
    name_run.font.color.rgb = COLOR_BLACK

    if data["headline"]:
        hl_p = document.add_paragraph()
        hl_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        hl_p.paragraph_format.space_after = Pt(1.5)
        hl_run = hl_p.add_run(data["headline"])
        hl_run.font.name = FONT_NAME
        hl_run.font.size = Pt(9.5)
        hl_run.font.color.rgb = COLOR_TEXT

    if data["contact_line"]:
        contact_p = document.add_paragraph()
        contact_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        contact_p.paragraph_format.space_after = Pt(1.5)
        c_run = contact_p.add_run(data["contact_line"])
        c_run.font.name = FONT_NAME
        c_run.font.size = Pt(9.2)
        c_run.font.color.rgb = COLOR_TEXT

    if data["links"]:
        links_p = document.add_paragraph()
        links_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        links_p.paragraph_format.space_after = Pt(6)
        for idx, link in enumerate(data["links"]):
            if idx > 0:
                sep = links_p.add_run(" | ")
                sep.font.name = FONT_NAME
                sep.font.size = Pt(9.2)
            _add_hyperlink(links_p, link["label"], link["url"], font_size=9.2)

    if data["summary"]:
        _add_section_heading(document, "Summary")
        summary_p = document.add_paragraph(data["summary"])
        summary_p.paragraph_format.space_after = Pt(4)
        summary_p.paragraph_format.line_spacing = 1.15

    if data["experience"]:
        _add_section_heading(document, "Experience")
        for role in data["experience"]:
            left_parts = [(role["title"], True)]
            if role["employer"]:
                left_parts.append((f" — {role['employer']}", False))
            _add_two_col_row(document, left_parts, role["location"] or "", right_italic=True, space_before=3.5)

            if role["dates"]:
                dates_p = document.add_paragraph()
                dates_p.paragraph_format.space_before = Pt(0)
                dates_p.paragraph_format.space_after = Pt(1.5)
                dates_p.paragraph_format.keep_with_next = True
                dates_run = dates_p.add_run(role["dates"])
                dates_run.italic = True
                dates_run.font.name = FONT_NAME
                dates_run.font.size = Pt(9)
                dates_run.font.color.rgb = COLOR_TEXT

            if role["summary"]:
                s_p = document.add_paragraph(role["summary"])
                s_p.paragraph_format.space_after = Pt(2)
                s_p.paragraph_format.line_spacing = 1.12

            for achievement in role["achievements"]:
                _add_bullet(document, achievement)

    if data["projects"]:
        _add_section_heading(document, "Projects")
        for item in data["projects"]:
            header_p = document.add_paragraph()
            header_p.paragraph_format.space_before = Pt(3)
            header_p.paragraph_format.space_after = Pt(1.5)
            header_p.paragraph_format.keep_with_next = True
            p_run = header_p.add_run(item["name"])
            p_run.bold = True
            p_run.font.name = FONT_NAME
            p_run.font.size = Pt(9.8)
            if item["subtitle"]:
                sub_run = header_p.add_run(f" — {item['subtitle']}")
                sub_run.bold = True
                sub_run.font.name = FONT_NAME
                sub_run.font.size = Pt(9.8)

            if item["achievements"]:
                for bullet_text in item["achievements"]:
                    _add_bullet(document, bullet_text)
            elif item["summary"]:
                _add_bullet(document, item["summary"])

            if item["url"]:
                url_p = document.add_paragraph(style="List Bullet")
                url_p.paragraph_format.space_before = Pt(0)
                url_p.paragraph_format.space_after = Pt(1.5)
                prefix = url_p.add_run("github : ")
                prefix.font.name = FONT_NAME
                prefix.font.size = Pt(9.2)
                _add_hyperlink(url_p, item["url"], item["url"], font_size=9.2)

    if data["education"]:
        _add_section_heading(document, "Education")
        for item in data["education"]:
            left_parts = []
            if item["degree"]:
                left_parts.append((item["degree"], True))
                if item["institution"]:
                    left_parts.append((f" — {item['institution']}", False))
            elif item["institution"]:
                left_parts.append((item["institution"], True))
            _add_two_col_row(document, left_parts, item["dates"] or "", right_italic=True, space_before=2.5)

    if data["skill_groups"]:
        _add_section_heading(document, "Skills")
        for group in data["skill_groups"]:
            bullet_p = document.add_paragraph(style="List Bullet")
            bullet_p.paragraph_format.space_before = Pt(0)
            bullet_p.paragraph_format.space_after = Pt(2)
            bullet_p.paragraph_format.line_spacing = 1.12
            cat_run = bullet_p.add_run(f"{group['category']}: ")
            cat_run.bold = True
            cat_run.font.name = FONT_NAME
            cat_run.font.size = Pt(9.3)
            val_run = bullet_p.add_run(", ".join(group["items"]))
            val_run.font.name = FONT_NAME
            val_run.font.size = Pt(9.3)
    elif data["skills"]:
        _add_section_heading(document, "Skills")
        _add_bullet(document, ", ".join(data["skills"]))

    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _add_section_heading(document: Document, title: str) -> None:
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.space_before = Pt(8)
    paragraph.paragraph_format.space_after = Pt(3)
    paragraph.paragraph_format.keep_with_next = True
    run = paragraph.add_run(title)
    run.bold = True
    run.font.name = FONT_NAME
    run.font.size = Pt(11.5)
    run.font.color.rgb = COLOR_BLACK
    _set_bottom_border(paragraph, BORDER_COLOR_HEX)


def _add_two_col_row(
    document: Document,
    left_runs: list[tuple[str, bool]],
    right_text: str,
    *,
    right_italic: bool = False,
    space_before: float = 0,
) -> None:
    table = document.add_table(rows=1, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _remove_table_borders(table)
    _set_table_col_widths(table, [Inches(5.4), Inches(2.0)])

    left_cell, right_cell = table.rows[0].cells
    _clear_cell_margins(left_cell)
    _clear_cell_margins(right_cell)

    lp = left_cell.paragraphs[0]
    lp.paragraph_format.space_before = Pt(space_before)
    lp.paragraph_format.space_after = Pt(0.5)
    lp.paragraph_format.keep_with_next = True
    for text, is_bold in left_runs:
        run = lp.add_run(text)
        run.bold = is_bold
        run.font.name = FONT_NAME
        run.font.size = Pt(9.8)
        run.font.color.rgb = COLOR_BLACK

    rp = right_cell.paragraphs[0]
    rp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    rp.paragraph_format.space_before = Pt(space_before)
    rp.paragraph_format.space_after = Pt(0.5)
    rp.paragraph_format.keep_with_next = True
    if right_text:
        r_run = rp.add_run(right_text)
        r_run.italic = right_italic
        r_run.font.name = FONT_NAME
        r_run.font.size = Pt(9.2)
        r_run.font.color.rgb = COLOR_TEXT


def _add_bullet(document: Document, text: str) -> None:
    bullet = document.add_paragraph(style="List Bullet")
    bullet.paragraph_format.space_before = Pt(0)
    bullet.paragraph_format.space_after = Pt(1.8)
    bullet.paragraph_format.line_spacing = 1.12
    run = bullet.add_run(text)
    run.font.name = FONT_NAME
    run.font.size = Pt(9.3)
    run.font.color.rgb = COLOR_TEXT


def _add_hyperlink(paragraph, text: str, url: str, font_size: float = 9.2) -> None:
    part = paragraph.part
    r_id = part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)
    new_run = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    r_fonts = OxmlElement("w:rFonts")
    r_fonts.set(qn("w:ascii"), FONT_NAME)
    r_fonts.set(qn("w:hAnsi"), FONT_NAME)
    r_pr.append(r_fonts)
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "111111")
    r_pr.append(color)
    u = OxmlElement("w:u")
    u.set(qn("w:val"), "single")
    r_pr.append(u)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(font_size * 2)))
    r_pr.append(sz)
    new_run.append(r_pr)
    t = OxmlElement("w:t")
    t.text = text
    new_run.append(t)
    hyperlink.append(new_run)
    paragraph._p.append(hyperlink)


def _set_bottom_border(paragraph, color_hex: str) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), color_hex)
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _remove_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "none")
        borders.append(el)
    tbl_pr.append(borders)


def _set_table_col_widths(table, widths) -> None:
    for row in table.rows:
        for cell, width in zip(row.cells, widths):
            cell.width = width


def _clear_cell_margins(cell) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side in ("top", "left", "bottom", "right"):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), "0")
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _safe_http_url(value: str | None) -> str | None:
    if not value:
        return None
    clean = str(value).strip()
    return clean if clean.startswith(("http://", "https://")) else None


def _normalize_compare(value: str) -> str:
    return " ".join(value.casefold().split())


def _date_range(start: str | None, end: str | None, current: bool = False) -> str:
    if current:
        end = "Present"
    return " – ".join(str(value).strip() for value in (start, end) if value and str(value).strip())
