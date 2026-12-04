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
