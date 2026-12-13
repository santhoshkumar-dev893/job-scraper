"""Common pieces for job sources."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterator, Protocol

from ingest.models import RawJob

log = logging.getLogger(__name__)


@dataclass
class Company:
    name: str
    ats: str           # greenhouse | lever | ashby
    slug: str
    note: str | None = None
    # Workday only: careers host ("nvidia.wd5.myworkdayjobs.com") and site name
    # ("NVIDIAExternalCareerSite"), both read off the company's careers URL.
    host: str | None = None
    site: str | None = None


@dataclass
class FetchResult:
    """What one source returned for one unit of work (one company board, or one search query)."""

    provider: str
    key: str                       # company slug or search query
    jobs: list[RawJob] = field(default_factory=list)
    # True when the response lists every open job for this key. Only then can
    # jobs missing from it be marked closed.
    complete: bool = False
    error: str | None = None
    not_found: bool = False        # the board does not exist (bad slug), not a transient failure

    @property
    def ok(self) -> bool:
        return self.error is None


class Source(Protocol):
    provider: str

    def fetch(self) -> Iterator[FetchResult]:
        ...


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_epoch_ms(value) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
