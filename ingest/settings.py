"""
Settings for the ingest pipeline, read from environment variables.

Nothing here connects to a database or an API, so importing it is always safe.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

PACKAGE_DIR = Path(__file__).resolve().parent

# Bump this when the extraction prompt or rules change in a way that should
# invalidate cached extractions. It is part of the extraction cache key.
EXTRACTION_VERSION = "2026-12-15.1"


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw not in (None, "") else default


def _list(name: str, default: list[str]) -> list[str]:
    raw = os.environ.get(name)
    if not raw:
        return default
    return [part.strip() for part in raw.split(",") if part.strip()]


@dataclass(frozen=True)
class Settings:
    # --- Database ---
    supabase_url: str | None = field(default_factory=lambda: os.environ.get("SUPABASE_URL"))
    supabase_key: str | None = field(default_factory=lambda: os.environ.get("SUPABASE_SERVICE_ROLE_KEY"))
    jobs_table: str = "jobs"

    # --- HTTP ---
    # Identify the crawler honestly. Set INGEST_USER_AGENT to include a contact URL or email.
    user_agent: str = field(default_factory=lambda: os.environ.get(
        "INGEST_USER_AGENT", "SetuHireJobsBot/1.0 (+https://setuhire.com/bot)"
    ))
    http_timeout_s: float = field(default_factory=lambda: _float("INGEST_HTTP_TIMEOUT_SECONDS", 30.0))
    http_max_retries: int = field(default_factory=lambda: _int("INGEST_HTTP_MAX_RETRIES", 3))
    # Minimum gap between two requests to the same host.
    per_host_interval_s: float = field(default_factory=lambda: _float("INGEST_PER_HOST_INTERVAL_SECONDS", 1.0))

    # --- What to ingest ---
    companies_file: Path = field(default_factory=lambda: Path(
        os.environ.get("INGEST_COMPANIES_FILE", str(PACKAGE_DIR / "companies.json"))
    ))
    # Only jobs located in these countries are kept (matched against location text).
    countries: list[str] = field(default_factory=lambda: _list("INGEST_COUNTRIES", ["India"]))
    # "tech" keeps only tech, data, product and product-design roles (see ingest/roles.py).
    # "all" keeps every role. Empty counts as unset.
    role_filter: str = field(default_factory=lambda: (os.environ.get("INGEST_ROLE_FILTER") or "all").lower())

    # --- Adzuna (licensed aggregator API, optional) ---
    adzuna_app_id: str | None = field(default_factory=lambda: os.environ.get("ADZUNA_APP_ID"))
    adzuna_app_key: str | None = field(default_factory=lambda: os.environ.get("ADZUNA_APP_KEY"))
    adzuna_country: str = field(default_factory=lambda: os.environ.get("ADZUNA_COUNTRY", "in"))
    adzuna_queries: list[str] = field(default_factory=lambda: _list(
        "ADZUNA_QUERIES",
        # "all" = every new job in each city, of any kind (accounts, nursing,
        # teaching, civil, sales, IT...). Adzuna's category becomes the job's
        # department. Keywords ("accountant,nurse") narrow it down instead.
        ["all"],
    ))
    adzuna_locations: list[str] = field(default_factory=lambda: _list(
        "ADZUNA_LOCATIONS",
        # South India first (Dec 2026). Change without code via the ADZUNA_LOCATIONS repo variable.
        ["Chennai", "Coimbatore", "Madurai", "Bangalore", "Hyderabad", "Kochi"],
    ))
    adzuna_max_days_old: int = field(default_factory=lambda: _int("ADZUNA_MAX_DAYS_OLD", 2))
    adzuna_max_pages: int = field(default_factory=lambda: _int("ADZUNA_MAX_PAGES", 20))

    # --- Run behaviour ---
    save_batch_size: int = field(default_factory=lambda: _int("INGEST_SAVE_BATCH_SIZE", 10))
    # Freshness is the product. Search results (Adzuna) posted more than
    # fresh_days ago are not saved, and job_manager.py expires stored ones.
    # Company boards are checked daily and close as soon as a job leaves the
    # board, so they may stay while listed, up to board_max_days.
    fresh_days: int = field(default_factory=lambda: _int("JOB_FRESH_DAYS", 7))
    board_max_days: int = field(default_factory=lambda: _int("JOB_BOARD_MAX_DAYS", 30))
    max_new_jobs_per_run: int = field(default_factory=lambda: _int("INGEST_MAX_NEW_JOBS_PER_RUN", 3000))
    # The run exits non-zero when more than this share of sources fail.
    max_source_failure_ratio: float = field(default_factory=lambda: _float("INGEST_MAX_SOURCE_FAILURE_RATIO", 0.5))

    # --- LLM ---
    # Empty counts as unset (GitHub passes "" for a missing variable).
    llm_enabled: bool = field(default_factory=lambda: (os.environ.get("INGEST_LLM_ENABLED") or "true").lower() != "false")
    # AI REQUESTS per daily run (a request reads up to llm_batch_size jobs).
    # Gemini 3.x Flash-Lite free tier: 500 requests a day. 330 for the daily run
    # plus up to 5 an hour for catch-ups (120) stays under it. Raise with billing on.
    llm_max_calls_per_run: int = field(default_factory=lambda: _int("INGEST_LLM_MAX_CALLS_PER_RUN", 330))
    # Jobs per AI request. 5 x 330 = up to ~1,650 jobs read a day on the free tier.
    llm_batch_size: int = field(default_factory=lambda: _int("INGEST_LLM_BATCH_SIZE", 5))
    # AI requests per hourly `enrich-pending` run.
    pending_max_calls: int = field(default_factory=lambda: _int("INGEST_PENDING_MAX_CALLS", 5))
    # "llm": the AI reads every job and jobs stay hidden until it has (default).
    # "rules": the old dictionary + rules mode, AI only for gaps.
    skills_source: str = field(default_factory=lambda: (os.environ.get("INGEST_SKILLS_SOURCE") or "llm").lower())
    # AI calls run in parallel; LLM_MIN_INTERVAL_SECONDS still spaces all calls
    # (4 s on Gemini's free tier = 15 a minute; set it to 1 with billing on).
    llm_workers: int = field(default_factory=lambda: _int("INGEST_LLM_WORKERS", 4))
    # Stop starting AI calls after this many minutes; new jobs not read by then
    # are not saved (tomorrow's run sees them again). Keeps the run inside its timeout.
    llm_max_minutes: float = field(default_factory=lambda: _float("INGEST_LLM_MAX_MINUTES", 30))


def load() -> Settings:
    return Settings()
