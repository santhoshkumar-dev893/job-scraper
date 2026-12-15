"""Data shapes passed between sources, enrichment and storage."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class RawJob:
    """A job exactly as one source reported it, before enrichment."""

    provider: str                  # "greenhouse", "lever", "ashby", "adzuna"
    source_job_id: str             # the source's own id for the posting
    title: str
    company: str
    url: str                       # link to the original posting (always shown to users)
    location: str = ""             # free-text location from the source
    description_html: str = ""     # HTML (or plain text) description
    posted_at: datetime | None = None
    department: str | None = None
    employment_type: str | None = None
    workplace_type: str | None = None   # "remote" | "hybrid" | "onsite" when the source says
    salary_min: float | None = None     # in the source's currency and interval
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_interval: str | None = None  # "year" | "month" | ...
    company_key: str | None = None      # board slug, used for liveness checks
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def job_id(self) -> str:
        """Primary key in the jobs table. Prefixed so ids from two sources never collide."""
        return f"{self.provider}:{self.source_job_id}"


@dataclass
class JobFacts:
    """Structured facts used by SetuHire scoring. Any field may be unknown."""

    ctc_min_lpa: float | None = None
    ctc_max_lpa: float | None = None
    exp_min_years: float | None = None
    exp_max_years: float | None = None
    notice_period_days: int | None = None
    work_mode: str | None = None        # "remote" | "hybrid" | "onsite"
    city: str | None = None
    cities: list[str] = field(default_factory=list)

    def missing(self) -> list[str]:
        """Names of the scoring facts still unknown."""
        out = []
        if self.ctc_min_lpa is None and self.ctc_max_lpa is None:
            out.append("ctc")
        if self.exp_min_years is None and self.exp_max_years is None:
            out.append("experience")
        if self.work_mode is None:
            out.append("work_mode")
        return out


@dataclass
class SkillDetail:
    name: str
    category: str
    requirement: str      # mandatory | preferred | optional | unspecified
    confidence: float
    sources: list[str]
    evidence: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "category": self.category,
            "requirement": self.requirement,
            "confidence": round(self.confidence, 3),
            "sources": self.sources,
            "evidence": self.evidence,
        }


@dataclass
class Extraction:
    """Everything enrichment produced for one description."""

    skills: list[SkillDetail] = field(default_factory=list)
    facts: JobFacts = field(default_factory=JobFacts)
    # rules_only | llm_ok | llm_partial | llm_failed | llm_skipped | cached | llm_pending
    status: str = "rules_only"
    model: str | None = None
    warnings: list[str] = field(default_factory=list)
    # Job profile from the AI: function, domain, seniority, shift, qualifications.
    profile: dict[str, Any] | None = None
    # True when the AI has not read this job yet (Gemini-only mode): the job is
    # saved hidden and shown once the AI has read it.
    pending: bool = False
    # True when the AI could not read it because of a daily limit (budget, time
    # limit, quota). Such new jobs are not saved; if still listed tomorrow they
    # are read then ("quality over quantity").
    over_limit: bool = False
