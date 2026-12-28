import re
from datetime import date
from typing import Any

from talent_api.domain.taxonomy import SKILL_ALIASES

_YEAR_MONTH = re.compile(r"^(?P<year>\d{4})[-/](?P<month>\d{1,2})$")
_YEAR_ONLY = re.compile(r"^\d{4}$")
_MONTH_YEAR = re.compile(r"^(?P<month>\d{1,2})/(?P<year>\d{4})$")
_MONTH_NAMES = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7,
    "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9,
    "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def normalize_year_month(value: Any) -> str | None:
    """Normalize month-specific dates to YYYY-MM without inventing missing months."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, date):
        return f"{value.year:04d}-{value.month:02d}"
    text = str(value).strip()
    match = _YEAR_MONTH.fullmatch(text)
    if match:
        year, month = int(match.group("year")), int(match.group("month"))
    else:
        match = _MONTH_YEAR.fullmatch(text)
        if match:
            year, month = int(match.group("year")), int(match.group("month"))
        elif _YEAR_ONLY.fullmatch(text):
            return None
        else:
            parts = re.fullmatch(r"([A-Za-z]+)[,\s]+(\d{4})", text)
            if not parts:
                return None
            month = _MONTH_NAMES.get(parts.group(1).lower())
            year = int(parts.group(2))
            if month is None:
                return None
    if not 1 <= month <= 12 or not 1 <= year <= 9999:
        return None
    return f"{year:04d}-{month:02d}"


def canonical_skill(raw_name: str) -> str:
    """Map known skill spellings to a canonical label; strip prefixes and parentheticals."""
    normalized = re.sub(r"\s+", " ", raw_name.strip())
    if ":" in normalized and len(normalized.split(":", 1)[0]) <= 32:
        normalized = normalized.split(":", 1)[1].strip()
    without_parens = re.sub(r"\([^)]*\)", "", normalized).strip()
    base = without_parens or normalized
    key = re.sub(r"[^a-z0-9+#.]", "", base.casefold())
    return SKILL_ALIASES.get(key, normalized)
