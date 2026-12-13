"""
Cheap, deterministic extraction that runs before any LLM call.

Covers the patterns Indian job posts use most often:
- CTC:        "₹25-35 LPA", "25 to 35 lakhs", "INR 12,00,000 - 18,00,000", "upto 40 LPA", "1.2 Cr"
- Experience: "5-8 years", "5+ yrs of experience", "minimum 3 years", "at least 4 years"
- Notice:     "immediate joiners", "notice period of 30 days", "join within 15 days"
- Work mode:  "remote", "hybrid", "work from office"
- Skill levels from the section a skill appears in ("Requirements" vs "Nice to have")
  or from words on the same line ("must", "good to have").

Anything these rules cannot find is left as None for the LLM to fill.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ingest.models import JobFacts, RawJob

# --------------------------------------------------------------------------- #
# CTC
# --------------------------------------------------------------------------- #
_NUM = r"(\d+(?:\.\d+)?)"
_CUR = r"(?:₹|rs\.?|inr)?\s*"
_SEP = r"\s*(?:-|–|—|to)\s*"
_LAKH = r"(?:lpa|l\.p\.a\.?|lakhs?(?:\s+per\s+annum)?|lacs?|l)\b"
_CRORE = r"(?:cr|crores?)\b"

_CTC_CONTEXT = re.compile(r"\b(ctc|salary|compensation|package|pay|remuneration|stipend)\b", re.I)

_LAKH_RANGE = re.compile(rf"{_CUR}{_NUM}\s*(?:{_LAKH})?{_SEP}{_CUR}{_NUM}\s*({_LAKH}|{_CRORE})", re.I)
_LAKH_SINGLE = re.compile(rf"(up\s*to|upto|max(?:imum)?|min(?:imum)?)?\s*{_CUR}{_NUM}\s*({_LAKH}|{_CRORE})", re.I)
_RUPEE_RANGE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]{6,})\s*(?:-|–|—|to)\s*(?:₹|rs\.?|inr)?\s*([\d,]{6,})", re.I)
_RUPEE_SINGLE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]{6,})", re.I)

_RUPEE_BEFORE = re.compile(r"\s*(?:₹|rs\.?|inr)", re.I)

MIN_LPA, MAX_LPA = 1.0, 500.0


def _to_lpa(value: float, unit: str) -> float:
    return value * 100 if unit.lower().startswith("cr") else value


def _valid_lpa(*values: float | None) -> bool:
    return all(v is None or MIN_LPA <= v <= MAX_LPA for v in values)


def _has_context(text: str, start: int, window: int = 60) -> bool:
    return bool(_CTC_CONTEXT.search(text[max(0, start - window): start + window]))


def ctc_from_text(text: str) -> tuple[float | None, float | None]:
    """Return (min, max) CTC in ₹ lakhs per annum, or (None, None)."""
    if not text:
        return None, None

    for m in _LAKH_RANGE.finditer(text):
        unit = m.group(3)
        # A bare "l" or "lakhs" needs a salary word nearby; "LPA" or "Cr" is enough on its own.
        if unit.lower() in ("l", "lakh", "lakhs", "lac", "lacs") and not _has_context(text, m.start()):
            continue
        if unit.lower() == "l" and not _RUPEE_BEFORE.match(m.group(0)):
            continue
        lo, hi = _to_lpa(float(m.group(1)), unit), _to_lpa(float(m.group(2)), unit)
        if lo > hi:
            lo, hi = hi, lo
        if _valid_lpa(lo, hi):
            return lo, hi

    for m in _RUPEE_RANGE.finditer(text):
        lo = float(m.group(1).replace(",", "")) / 1e5
        hi = float(m.group(2).replace(",", "")) / 1e5
        if lo > hi:
            lo, hi = hi, lo
        if _valid_lpa(lo, hi) and _has_context(text, m.start(), 120):
            return lo, hi

    for m in _LAKH_SINGLE.finditer(text):
        qualifier, value, unit = (m.group(1) or "").lower(), float(m.group(2)), m.group(3)
        if unit.lower() == "l" and not _RUPEE_BEFORE.search(m.group(0)):
            continue  # "10L" alone is too ambiguous (users, loans, litres)
        is_lpa = unit.lower().replace(".", "").startswith("lpa") or unit.lower().startswith("cr")
        if not is_lpa and not _has_context(text, m.start()):
            continue
        v = _to_lpa(value, unit)
        if not _valid_lpa(v):
            continue
        if qualifier.startswith(("up", "max")):
            return None, v
        if qualifier.startswith("min"):
            return v, None
        return v, v

    for m in _RUPEE_SINGLE.finditer(text):
        v = float(m.group(1).replace(",", "")) / 1e5
        if _valid_lpa(v) and _has_context(text, m.start(), 120):
            return v, v

    return None, None


def ctc_from_salary(job: RawJob) -> tuple[float | None, float | None]:
    """Convert a structured salary from the source to ₹ LPA. Only INR is converted."""
    if (job.salary_currency or "").upper() != "INR":
        return None, None
    interval = (job.salary_interval or "year").lower()
    factor = 12 if interval.startswith("month") else 1
    lo = job.salary_min * factor / 1e5 if job.salary_min else None
    hi = job.salary_max * factor / 1e5 if job.salary_max else None
    if not _valid_lpa(lo, hi):
        return None, None
    return lo, hi


# --------------------------------------------------------------------------- #
# Experience
# --------------------------------------------------------------------------- #
_YEARS = r"(?:years?|yrs?)"
_EXP_RANGE = re.compile(rf"{_NUM}\s*(?:-|–|—|to)\s*{_NUM}\s*\+?\s*{_YEARS}", re.I)
_EXP_PLUS = re.compile(rf"{_NUM}\s*\+\s*{_YEARS}|{_NUM}\s*{_YEARS}\s*\+", re.I)
_EXP_MIN = re.compile(rf"(?:minimum(?:\s+of)?|min\.?|at\s+least|over|more\s+than)\s+{_NUM}\s*\+?\s*{_YEARS}", re.I)
_EXP_PLAIN = re.compile(rf"\b{_NUM}\s*{_YEARS}\b", re.I)
_EXP_CONTEXT = re.compile(r"\b(experience|exp\b|industry|professional|working|work)\b", re.I)
_NOT_EXP_CONTEXT = re.compile(r"\b(old|age|warranty|contract|tenure|bond)\b", re.I)

MAX_YEARS = 40


def _exp_context(text: str, start: int, end: int) -> bool:
    window = text[max(0, start - 40): end + 60]
    return bool(_EXP_CONTEXT.search(window)) and not _NOT_EXP_CONTEXT.search(window)


def experience_from_text(text: str) -> tuple[float | None, float | None]:
    """Return (min, max) years of experience asked for, or (None, None).

    When a post lists several requirements ("5+ years overall, 2+ years with Go"),
    the overall one is usually the largest minimum, so that is returned.
    """
    if not text:
        return None, None
    found: list[tuple[float, float | None]] = []
    taken: list[tuple[int, int]] = []

    def free(m) -> bool:
        return all(m.end() <= s or m.start() >= e for s, e in taken)

    for m in _EXP_RANGE.finditer(text):
        lo, hi = float(m.group(1)), float(m.group(2))
        if lo <= hi <= MAX_YEARS and _exp_context(text, m.start(), m.end()):
            found.append((lo, hi))
            taken.append(m.span())
    for rx in (_EXP_MIN, _EXP_PLUS):
        for m in rx.finditer(text):
            if not free(m):
                continue
            val = next(g for g in m.groups() if g is not None)
            v = float(val)
            if v <= MAX_YEARS and _exp_context(text, m.start(), m.end()):
                found.append((v, None))
                taken.append(m.span())
    if not found:
        for m in _EXP_PLAIN.finditer(text):
            if not free(m):
                continue
            v = float(m.group(1))
            if 0 < v <= MAX_YEARS and _exp_context(text, m.start(), m.end()):
                found.append((v, None))
    if not found:
        return None, None
    return max(found, key=lambda r: r[0])


# --------------------------------------------------------------------------- #
# Notice period
# --------------------------------------------------------------------------- #
_IMMEDIATE = re.compile(r"\bimmediate(?:ly)?\s+(?:joiners?|joining|start|availability)\b|\bjoin\s+immediately\b", re.I)
_NOTICE = re.compile(
    rf"(?:notice\s+period|join(?:ing)?\s+within|serving\s+notice)[^.\n]{{0,40}}?(?:{_NUM}\s*(?:-|–|to)\s*)?{_NUM}\s*(days?|months?|weeks?)",
    re.I,
)


def notice_from_text(text: str) -> int | None:
    """Maximum notice period the employer accepts, in days."""
    if not text:
        return None
    m = _NOTICE.search(text)
    if m:
        value = float(m.group(2))
        unit = m.group(3).lower()
        days = value * (30 if unit.startswith("month") else 7 if unit.startswith("week") else 1)
        if 0 <= days <= 180:
            return int(days)
    if _IMMEDIATE.search(text):
        return 0
    return None


# --------------------------------------------------------------------------- #
# Work mode
# --------------------------------------------------------------------------- #
_MODES = {
    "remote": re.compile(r"\b(fully\s+remote|remote(?:-first|\s+role|\s+position)?|work\s+from\s+home|wfh)\b", re.I),
    "hybrid": re.compile(r"\bhybrid\b", re.I),
    "onsite": re.compile(r"\b(on-?site|in-?office|work\s+from\s+office|wfo)\b", re.I),
}
_NEGATED_REMOTE = re.compile(r"\b(not|no)\s+(a\s+)?remote\b", re.I)


def work_mode_from_text(location: str, text: str) -> str | None:
    """Work mode when exactly one mode is mentioned; None when unclear."""
    hay = f"{location}\n{text}"
    hits = {mode for mode, rx in _MODES.items() if rx.search(hay)}
    if "remote" in hits and _NEGATED_REMOTE.search(hay):
        hits.discard("remote")
        hits.add("onsite")
    return hits.pop() if len(hits) == 1 else None


# --------------------------------------------------------------------------- #
# Skill requirement levels
# --------------------------------------------------------------------------- #
_PREFERRED_HEAD = re.compile(
    r"nice[\s-]to[\s-]have|good[\s-]to[\s-]have|preferred|bonus|desired|desirable|\bplus\b|added advantage|optional",
    re.I,
)
_MANDATORY_HEAD = re.compile(
    r"requirement|must[\s-]have|qualifications|what you(?:'ll)? need|what we(?:'re| are) looking for|"
    r"you (?:have|bring|should have)|skills required|required skills|minimum|basic qualifications|who you are|"
    r"about you|eligibility",
    re.I,
)
_NEUTRAL_HEAD = re.compile(r"responsibilit|what you(?:'ll)? do|role|about (?:us|the)|benefits|perks|why join", re.I)
_PREFERRED_LINE = re.compile(r"nice[\s-]to[\s-]have|would be nice|nice if|good[\s-]to[\s-]have|preferred|\bbonus\b|\bis a plus\b|\bplus\b|desirable|advantage", re.I)
_MANDATORY_LINE = re.compile(r"\bmust\b|\brequired\b|\bmandatory\b|\bessential\b|\bstrong (?:experience|knowledge|proficiency)\b", re.I)

_HEADING = re.compile(r"^\s*(#{1,6}\s+.+|\*\*[^*]{2,80}\*\*:?\s*|__[^_]{2,80}__:?\s*|[A-Z][^.!?]{2,60}:\s*)$")


@dataclass
class Line:
    start: int
    end: int
    text: str
    section: str   # mandatory | preferred | unspecified


def _section_of(heading: str) -> str:
    if _PREFERRED_HEAD.search(heading):
        return "preferred"
    if _MANDATORY_HEAD.search(heading):
        return "mandatory"
    return "unspecified"


def split_lines(markdown: str) -> list[Line]:
    lines: list[Line] = []
    section = "unspecified"
    pos = 0
    for raw in markdown.splitlines(keepends=True):
        stripped = raw.strip()
        if stripped and _HEADING.match(stripped):
            section = "unspecified" if _NEUTRAL_HEAD.search(stripped) and not _MANDATORY_HEAD.search(stripped) \
                else _section_of(stripped)
        lines.append(Line(pos, pos + len(raw), raw, section))
        pos += len(raw)
    return lines


def level_at(lines: list[Line], offset: int) -> str:
    """Requirement level for a skill mentioned at a character offset."""
    for line in lines:
        if line.start <= offset < line.end:
            if _PREFERRED_LINE.search(line.text):
                return "preferred"
            if _MANDATORY_LINE.search(line.text):
                return "mandatory"
            return line.section
    return "unspecified"


# --------------------------------------------------------------------------- #
# All facts
# --------------------------------------------------------------------------- #
def facts_from_rules(job: RawJob, description_md: str, cities: list[str]) -> JobFacts:
    lo, hi = ctc_from_salary(job)
    if lo is None and hi is None:
        lo, hi = ctc_from_text(description_md)
    exp_lo, exp_hi = experience_from_text(description_md)
    return JobFacts(
        ctc_min_lpa=round(lo, 2) if lo is not None else None,
        ctc_max_lpa=round(hi, 2) if hi is not None else None,
        exp_min_years=exp_lo,
        exp_max_years=exp_hi,
        notice_period_days=notice_from_text(description_md),
        work_mode=job.workplace_type or work_mode_from_text(job.location, description_md),
        city=cities[0] if cities else None,
        cities=cities,
    )
