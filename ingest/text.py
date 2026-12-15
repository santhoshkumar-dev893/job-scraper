"""HTML to Markdown conversion and text normalisation. Local only, no API calls."""
from __future__ import annotations

import hashlib
import html as html_lib
import re

from bs4 import BeautifulSoup
from markdownify import markdownify as md

_DROP_TAGS = ["script", "style", "nav", "footer", "header", "iframe", "noscript", "form"]


def html_to_markdown(raw: str | None) -> str:
    """Convert a job description to clean Markdown.

    Handles HTML that a source sends entity-escaped (Greenhouse does this).
    Returns "" for empty input.
    """
    if not raw or not raw.strip():
        return ""
    text = raw
    # Greenhouse returns "&lt;p&gt;..." — unescape once if the payload has no real tags.
    if "<" not in text and "&lt;" in text:
        text = html_lib.unescape(text)

    soup = BeautifulSoup(text, "html.parser")
    for tag in soup.find_all(_DROP_TAGS):
        tag.decompose()

    out = md(str(soup), heading_style="ATX", bullets="-", strip=["img"])
    lines: list[str] = []
    prev_blank = False
    for line in out.splitlines():
        line = line.rstrip()
        if not line.strip():
            if not prev_blank:
                lines.append("")
            prev_blank = True
        else:
            lines.append(line)
            prev_blank = False
    return "\n".join(lines).strip()


def normalize_ws(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def content_hash(description: str) -> str:
    """Stable hash of a description, used as the extraction cache key."""
    norm = normalize_ws(description).lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


_COMPANY_SUFFIX = re.compile(
    r"\b(private|pvt|limited|ltd|llp|inc|incorporated|corp|corporation|technologies|technology|"
    r"solutions|software|labs|india)\b\.?",
    re.IGNORECASE,
)


def dedup_key(company: str, title: str, city: str | None) -> str:
    """Key for spotting the same job posted on two sources.

    Company suffixes and punctuation are dropped so "Acme Technologies Pvt Ltd"
    and "Acme" match. The city is part of the key, so the same title in two
    cities stays two jobs.
    """
    def norm(v: str | None) -> str:
        v = _COMPANY_SUFFIX.sub(" ", v or "")
        v = re.sub(r"[^a-z0-9]+", " ", v.lower())
        return normalize_ws(v)

    title_norm = re.sub(r"[^a-z0-9]+", " ", (title or "").lower())
    raw = f"{norm(company)}|{normalize_ws(title_norm)}|{(city or '').lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


# ---- Trimming a posting before the AI reads it ----
# Sections that say nothing about the job's skills, facts or profile.
_DROP_SECTION = re.compile(
    r"benefit|perk|what we offer|we offer|why join|why work|life at|our culture|culture|"
    r"equal (employment )?opportunit|\beeo\b|diversity|inclusion|accommodation|privacy|"
    r"how to apply|application process|hiring process|interview process|disclaimer|"
    r"recruitment fraud|beware|note to (agencies|recruiters)",
    re.IGNORECASE,
)
# About-the-company sections: the first lines often name the industry (the job's domain).
_ABOUT_SECTION = re.compile(
    r"^about (?!(the |this )?(role|job|position|opportunity|you|the candidate))[\w&.,'\- ]{1,40}$|"
    r"who we are|our company|company overview",
    re.IGNORECASE,
)
# Boilerplate paragraphs that can appear anywhere.
_DROP_PARAGRAPH = re.compile(
    r"equal opportunity employer|without regard to (race|religion|gender)|reasonable accommodation|"
    r"we (do not|don't) (charge|ask for) (any )?(fee|money)|privacy (policy|notice)",
    re.IGNORECASE,
)
ABOUT_KEEP_CHARS = 400
TRIM_MAX_CHARS = 6000


def _heading_text(line: str) -> str | None:
    """The heading text if this line is a heading: '## X', '**X**', or a short 'X:' line."""
    s = line.strip()
    if s.startswith("#"):
        return s.lstrip("#").strip().strip("*").strip()
    m = re.fullmatch(r"\*\*(.{2,60}?)\*\*:?", s)
    if m:
        return m.group(1).strip()
    if s.endswith(":") and 2 <= len(s) <= 60 and not s.startswith(("-", "*")):
        return s[:-1].strip()
    return None


def _cut_at_sentence(line: str, limit: int) -> str:
    """The start of `line`, cut at the last sentence end within `limit` characters
    (or the last word if there is none). Always a prefix, so it stays word for word."""
    head = line[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?](\s|$)", head)]
    if ends:
        return head[: ends[-1]].rstrip()
    space = head.rfind(" ")
    return head[:space] if space > 0 else head


def trim_for_ai(markdown: str, max_chars: int = TRIM_MAX_CHARS) -> str:
    """Keep what the AI needs (role, duties, requirements, pay, place, the first
    lines about the company) and drop benefits, legal and how-to-apply text.

    Lines are kept word for word, so evidence the AI quotes is still found in
    the original posting."""
    if not markdown:
        return ""
    out: list[str] = []
    mode = "keep"            # keep | drop | about
    about_used = 0
    for line in markdown.splitlines():
        heading = _heading_text(line)
        if heading is not None:
            if _DROP_SECTION.search(heading):
                mode = "drop"
                continue
            mode = "about" if _ABOUT_SECTION.search(heading) else "keep"
            about_used = 0
            out.append(line)
            continue
        if mode == "drop" or _DROP_PARAGRAPH.search(line):
            continue
        if mode == "about":
            room = ABOUT_KEEP_CHARS - about_used
            if room <= 0:
                continue
            if len(line) > room:
                line = _cut_at_sentence(line, room)
            about_used += len(line)
        out.append(line)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return text[:max_chars]
