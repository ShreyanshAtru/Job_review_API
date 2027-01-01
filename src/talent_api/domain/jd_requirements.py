"""Deterministic JD requirement parser v1 (zero LLM calls).

Extracts structured skill requirements from plain-text job descriptions using
the existing canonical SKILL_ALIASES taxonomy:

  {
      "mandatory": [...],          # sorted canonical skills (weight 1.0)
      "preferred": [...],          # sorted canonical skills (weight 0.3)
      "or_groups": [[...], ...],   # mutually alternative skill groups (1 unit)
      "or_group_sections": [...],  # "mandatory" (1.0) or "preferred" (0.3) per group
      "excluded": [...],           # negated skills ("No Python required")
  }

Rules:
- Section headings (standalone or inline):
    Mandatory/Required/Must have/Requirements -> mandatory
    Preferred/Nice to have/Plus/Bonus/Good to have -> preferred
    Responsibilities/About/Summary -> neutral reset (default mandatory)
- Inline clauses: "X is a plus", "X are a plus", "experience with X preferred",
  "nice to have X", "secondary" -> preferred for skills in that clause.
- OR patterns (same sentence/clause only, never across sentences):
    "A, B, or C", "A or B", "A/B" where A,B,C resolve to distinct canonical
    skills. Protects slash-containing aliases like "CI/CD".
- Negation guard: "No X required", "X not required", "X is not needed" -> exclude X.
- Conflict resolution: skill in both mandatory and preferred -> mandatory wins.
  Skill in an or_group -> removed from mandatory/preferred lists (group carries
  its section weight).
"""

from __future__ import annotations

import re
from typing import Any

from talent_api.domain.taxonomy import SKILL_ALIASES

_MANDATORY_HEADINGS = (
    r"mandatory\s+skills",
    r"required\s+skills",
    r"minimum\s+requirements",
    r"core\s+requirements",
    r"must[\s-]+have(?:\s+skills)?",
    r"mandatory",
    r"requirements",
    r"required",
    r"qualifications",
)
_PREFERRED_HEADINGS = (
    r"preferred\s+skills",
    r"nice[\s-]+to[\s-]+have(?:\s+skills)?",
    r"good[\s-]+to[\s-]+have(?:\s+skills)?",
    r"bonus\s+skills",
    r"optional\s+skills",
    r"desired\s+skills",
    r"plus\s+skills",
    r"preferred",
    r"nice[\s-]+to[\s-]+have",
    r"good[\s-]+to[\s-]+have",
    r"bonus",
    r"optional",
    r"plus",
)
_RESET_HEADINGS = (
    r"key\s+responsibilities",
    r"core\s+responsibilities",
    r"responsibilities",
    r"about\s+the\s+role",
    r"job\s+summary",
    r"what\s+you(?:'ll|\s+will)\s+do",
)

_HEADING_TOKEN_RE = re.compile(
    rf"(?:^|(?<=[.!?\n;])\s+)"
    rf"(?P<heading>{'|'.join(_MANDATORY_HEADINGS + _PREFERRED_HEADINGS + _RESET_HEADINGS)})"
    rf"\s*:",
    re.IGNORECASE,
)
_MANDATORY_SET_RE = re.compile(rf"^(?:{'|'.join(_MANDATORY_HEADINGS)})$", re.IGNORECASE)
_PREFERRED_SET_RE = re.compile(rf"^(?:{'|'.join(_PREFERRED_HEADINGS)})$", re.IGNORECASE)

_INLINE_PREFERRED_RE = re.compile(
    r"\b(?:is|are)\s+(?:a\s+)?(?:plus|preferred|optional|bonus|secondary|nice[\s-]+to[\s-]+have|good[\s-]+to[\s-]+have)\b"
    r"|\bpreferred\b|\bnice[\s-]+to[\s-]+have\b|\bgood[\s-]+to[\s-]+have\b"
    r"|\bbonus\b|\bas\s+a\s+plus\b|\bsecondary\s+for\b",
    re.IGNORECASE,
)

# Inline negation patterns — intentionally narrow to avoid stripping real skills.
_NEGATION_RES = (
    re.compile(
        r"\bno\s+(?P<span1>[^.!?\n;]{1,40}?)\s+(?:is\s+|are\s+)?(?:required|needed|necessary)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?P<span1>[^.!?\n;]{1,40}?)\s+(?:is|are)\s+not\s+(?:required|needed|necessary)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?P<span1>[^.!?\n;]{1,40}?)\s+not\s+(?:required|needed|necessary)\b",
        re.IGNORECASE,
    ),
)

# Protect aliases containing '/' (like "ci/cd") from being split as OR groups.
_SLASH_ALIASES = sorted(
    (alias for alias in SKILL_ALIASES if "/" in alias),
    key=len,
    reverse=True,
)
_SINGLE_ALIAS_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    (
        alias,
        canonical,
        re.compile(rf"(?<![\w+#]){re.escape(alias)}(?![\w+#]|\.[A-Za-z0-9])", re.IGNORECASE),
    )
    for alias, canonical in sorted(SKILL_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True)
]

# Precompiled OR phrase patterns:
# 1. "A, B, or C" / "A, B or C" / "A, B, C, or D"
_LIST_OR_RE = re.compile(
    r"(?P<prefix>(?:[A-Za-z0-9+#./-]+(?:\s+[A-Za-z0-9+#./-]+){0,2}\s*,\s*){1,6})"
    r"(?:and/or|or)\s+"
    r"(?P<last>[A-Za-z0-9+#./-]+(?:\s+[A-Za-z0-9+#./-]+){0,2})",
    re.IGNORECASE,
)
# 2. "A or B" (tight phrase, max 2 words per side so we don't join unrelated prose).
_PAIR_OR_RE = re.compile(
    r"(?P<left>[A-Za-z0-9+#./-]+(?:\s+[A-Za-z0-9+#./-]+)?)\s+or\s+"
    r"(?P<right>[A-Za-z0-9+#./-]+(?:\s+[A-Za-z0-9+#./-]+)?)",
    re.IGNORECASE,
)
# 3. "A/B" or "A/B/C"
_SLASH_OR_RE = re.compile(
    r"(?<![\w+#])(?P<group>[A-Za-z0-9+#.-]+(?:/[A-Za-z0-9+#.-]+){1,4})(?![\w+#])"
)


def extract_known_skills(text: str) -> set[str]:
    """Return canonical skills found in text using SKILL_ALIASES word boundaries."""
    found: set[str] = set()
    for _alias, canonical, pattern in _SINGLE_ALIAS_PATTERNS:
        if canonical in found:
            continue
        if pattern.search(text):
            found.add(canonical)
    return found


def _exact_alias_canonical(token: str) -> str | None:
    """Resolve a single candidate token to a canonical skill if it matches an alias."""
    cleaned = token.strip(" \t\r\n()[]{}.,;:!?\"'")
    if not cleaned:
        return None
    key = cleaned.casefold()
    if key in SKILL_ALIASES:
        return SKILL_ALIASES[key]
    # Also handle single-word or 2-word skill at the end of a phrase (e.g. "like Django" -> "Django").
    parts = cleaned.split()
    if len(parts) > 1:
        for size in range(min(3, len(parts)), 0, -1):
            tail = " ".join(parts[-size:]).casefold()
            if tail in SKILL_ALIASES:
                return SKILL_ALIASES[tail]
    return None


def _exact_slash_or_skills(token: str) -> list[str]:
    """Expand 'GitHub/GitLab' or 'using AWS/GCP/Azure' into canonical skills, protecting 'CI/CD'."""
    cleaned = token.strip(" \t\r\n()[]{}.,;:!?\"'")
    if not cleaned:
        return []
    # Allow leading prose words before a slash-group (e.g. "using GitHub/GitLab" -> "GitHub/GitLab").
    if " " in cleaned:
        tail = cleaned.split()[-1]
    else:
        tail = cleaned
    if "/" not in tail or tail.casefold() in SKILL_ALIASES:
        return []
    parts = [p.strip() for p in tail.split("/") if p.strip()]
    if len(parts) < 2:
        return []
    resolved: list[str] = []
    for part in parts:
        canon = SKILL_ALIASES.get(part.casefold())
        if canon is None:
            return []
        if canon not in resolved:
            resolved.append(canon)
    return resolved if len(resolved) >= 2 else []


def _leading_alias_canonical(token: str) -> tuple[list[str], bool]:
    """Resolve the LEADING skill (or slash-OR group) from the 'last' item after 'or'.

    Example: 'FastAPI with PostgreSQL' -> (['FastAPI'], True) so 'PostgreSQL'
    after 'with' is NOT mistakenly pulled into the OR group.
    """
    cleaned = token.strip(" \t\r\n()[]{}.,;:!?\"'")
    if not cleaned:
        return [], False
    first = cleaned.split()[0]
    slash = _exact_slash_or_skills(first)
    if slash:
        return slash, True
    parts = cleaned.split()
    for size in range(min(3, len(parts)), 0, -1):
        head = " ".join(parts[:size]).casefold()
        if head in SKILL_ALIASES:
            return [SKILL_ALIASES[head]], True
    return [], False


def _extract_or_groups_from_clause(clause: str) -> list[list[str]]:
    """Extract OR skill groups within a single sentence/clause."""
    groups: list[list[str]] = []
    seen_sets: set[frozenset[str]] = set()

    def _add(skills: list[str]) -> None:
        uniq = sorted(set(skills))
        if len(uniq) < 2:
            return
        fs = frozenset(uniq)
        if fs not in seen_sets:
            seen_sets.add(fs)
            groups.append(uniq)

    # Mask protected slash aliases (e.g. CI/CD) before slash-OR scanning.
    masked = clause
    for idx, alias in enumerate(_SLASH_ALIASES):
        masked = re.sub(re.escape(alias), f"__SLASH_ALIAS_{idx}__", masked, flags=re.IGNORECASE)

    # 1. List OR: "Django, Flask, or FastAPI" or "GitHub/GitLab, Jenkins, or Docker"
    for match in _LIST_OR_RE.finditer(masked):
        prefix_items = [p.strip() for p in match.group("prefix").split(",") if p.strip()]
        last_skills, last_ok = _leading_alias_canonical(match.group("last"))
        if not last_ok:
            continue
        valid_tail: list[str] = list(last_skills)
        # Walk backwards across prefix items so preceding prose words don't poison the group.
        for item in reversed(prefix_items):
            slash_skills = _exact_slash_or_skills(item)
            if slash_skills:
                valid_tail.extend(slash_skills)
                continue
            canon = _exact_alias_canonical(item)
            if canon is not None:
                valid_tail.append(canon)
            else:
                break
        _add(valid_tail)

    # 2. Pair OR: "Pinecone or PGVector", "PyTorch or TensorFlow"
    for match in _PAIR_OR_RE.finditer(masked):
        left_skills = _exact_slash_or_skills(match.group("left"))
        if not left_skills:
            c = _exact_alias_canonical(match.group("left"))
            left_skills = [c] if c else []
        right_skills, _ = _leading_alias_canonical(match.group("right"))
        if left_skills and right_skills:
            combined = left_skills + right_skills
            # Avoid duplicating a subset already covered by a larger list OR group.
            fs = frozenset(combined)
            if not any(fs.issubset(existing) for existing in seen_sets):
                _add(combined)

    # 3. Standalone slash OR: "AWS/GCP/Azure", "GitHub/GitLab"
    for match in _SLASH_OR_RE.finditer(masked):
        slash_skills = _exact_slash_or_skills(match.group("group"))
        if slash_skills:
            fs = frozenset(slash_skills)
            if not any(fs.issubset(existing) for existing in seen_sets):
                _add(slash_skills)

    # Drop any strict subset group (e.g. ["GitHub", "GitLab"] when ["Docker", "GitHub", "GitLab", "Jenkins"] exists).
    all_sets = [frozenset(g) for g in groups]
    filtered: list[list[str]] = []
    for g, gs in zip(groups, all_sets):
        if any(gs < other for other in all_sets):
            continue
        filtered.append(g)
    return filtered


def _split_sections(jd_text: str) -> list[tuple[str, str]]:
    """Split JD text into (section_kind, text) segments where section_kind in {'mandatory','preferred'}."""
    text = jd_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    matches = list(_HEADING_TOKEN_RE.finditer(text))
    if not matches:
        return [("mandatory", text)]

    segments: list[tuple[str, str]] = []
    if matches[0].start() > 0:
        preamble = text[: matches[0].start()].strip()
        if preamble:
            segments.append(("mandatory", preamble))

    for i, m in enumerate(matches):
        heading = " ".join(m.group("heading").strip().split())
        if _PREFERRED_SET_RE.fullmatch(heading):
            kind = "preferred"
        elif _MANDATORY_SET_RE.fullmatch(heading):
            kind = "mandatory"
        else:
            kind = "mandatory"
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        if body:
            segments.append((kind, body))
    return segments


def _split_sentences(text: str) -> list[str]:
    # Split on newlines and sentence boundaries without breaking decimal versions (e.g. Next.js, Node.js, 3.11).
    parts = re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z0-9])", text)
    return [p.strip() for p in parts if p.strip()]


def parse_jd_requirements(jd_text: str) -> dict[str, Any]:
    """Deterministically parse JD text into mandatory, preferred, or_groups, and excluded skills."""
    segments = _split_sections(jd_text)

    mandatory: set[str] = set()
    preferred: set[str] = set()
    excluded: set[str] = set()
    or_groups: list[list[str]] = []
    or_group_sections: list[str] = []
    or_seen: dict[frozenset[str], int] = {}

    for section_kind, body in segments:
        for sentence in _split_sentences(body):
            # 1. Negation guard first — strip excluded spans before scanning remaining skills.
            cleaned_sentence = sentence
            for neg_re in _NEGATION_RES:
                for neg_match in neg_re.finditer(cleaned_sentence):
                    span_skills = extract_known_skills(neg_match.group("span1"))
                    excluded.update(span_skills)
                cleaned_sentence = neg_re.sub(" ", cleaned_sentence)

            # 2. Determine clause-level importance (section preferred OR inline plus/preferred phrase).
            clause_kind = (
                "preferred"
                if (section_kind == "preferred" or _INLINE_PREFERRED_RE.search(cleaned_sentence))
                else "mandatory"
            )

            # 3. Extract OR groups strictly within this sentence/clause.
            clause_groups = _extract_or_groups_from_clause(cleaned_sentence)
            group_members_in_clause: set[str] = set()
            for grp in clause_groups:
                filtered_grp = sorted(s for s in grp if s not in excluded)
                if len(filtered_grp) < 2:
                    continue
                fs = frozenset(filtered_grp)
                if fs in or_seen:
                    # Mandatory wins if the same OR group appears in both mandatory and preferred contexts.
                    idx = or_seen[fs]
                    if clause_kind == "mandatory":
                        or_group_sections[idx] = "mandatory"
                else:
                    or_seen[fs] = len(or_groups)
                    or_groups.append(filtered_grp)
                    or_group_sections.append(clause_kind)
                group_members_in_clause.update(filtered_grp)

            # 4. Individual canonical skills in this sentence (excluding negated and OR-group members).
            found = extract_known_skills(cleaned_sentence) - excluded - group_members_in_clause
            if clause_kind == "preferred":
                preferred.update(found)
            else:
                mandatory.update(found)

    # Conflict resolution:
    # - Remove any skill excluded by negation from everywhere.
    mandatory -= excluded
    preferred -= excluded
    # - Remove any skill belonging to an OR group from mandatory/preferred lists (group carries weight).
    all_or_members = {s for g in or_groups for s in g}
    mandatory -= all_or_members
    preferred -= all_or_members
    # - If a skill appears in both mandatory and preferred, mandatory wins.
    preferred -= mandatory

    return {
        "mandatory": sorted(mandatory),
        "preferred": sorted(preferred),
        "or_groups": or_groups,
        "or_group_sections": or_group_sections,
        "excluded": sorted(excluded),
    }
