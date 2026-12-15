"""
Database access for ingest. Every write either succeeds or raises StoreError:
nothing is swallowed, so a failed save fails the run instead of losing jobs quietly.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, TypeVar

from ingest.models import Extraction, RawJob
from ingest.settings import EXTRACTION_VERSION
from ingest.text import content_hash, dedup_key

log = logging.getLogger(__name__)

T = TypeVar("T")
CHUNK = 200            # ids per IN (...) query; keeps URLs well under PostgREST limits
WRITE_ATTEMPTS = 3


class StoreError(Exception):
    pass


def _chunks(items: list[T], size: int = CHUNK) -> Iterable[list[T]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# Providers whose description text is used only to find skills, experience and
# city, and never stored or shown: the app shows those facts and sends people
# to the employer's own job page (the employer's site terms cover its text).
LINK_ONLY_PROVIDERS = {"workday"}


def shown_description(job: RawJob, description: str) -> str:
    if job.provider in LINK_ONLY_PROVIDERS:
        return f"Read the full job description on {job.company}'s careers site (Apply opens it)."
    return description


# job_state of a job the AI has not read yet (Gemini-only mode). It is saved
# with is_active=false, so the app (which reads only active jobs) doesn't show
# or score it until `enrich-pending` or a later run has read it.
PENDING_AI = "pending_ai"


def enriched_fields(extraction: Extraction) -> dict[str, Any]:
    """Columns that enrichment fills; also used when a pending job is read later."""
    f = extraction.facts
    p = extraction.profile or {}
    out = {
        "work_mode": f.work_mode,
        "ctc_min_lpa": f.ctc_min_lpa,
        "ctc_max_lpa": f.ctc_max_lpa,
        "exp_min_years": f.exp_min_years,
        "exp_max_years": f.exp_max_years,
        "notice_period_days": f.notice_period_days,
        # `skills` keeps the old shape (list of names) for existing readers.
        "skills": [s.name for s in extraction.skills],
        "skills_detail": [s.to_dict() for s in extraction.skills],
        "job_function": p.get("function"),
        "job_domain": p.get("domain"),
        "seniority": p.get("seniority") if p.get("seniority") not in (None, "unspecified") else None,
        "shift": p.get("shift") if p.get("shift") not in (None, "unspecified") else None,
        "qualifications": p.get("qualifications") or [],
        "extraction_status": extraction.status,
        "extraction_model": extraction.model,
        "extraction_version": EXTRACTION_VERSION,
    }
    if extraction.pending:
        out.update({"is_active": False, "job_state": PENDING_AI})
    else:
        out.update({"is_active": True, "job_state": None})
    return out


def to_row(job: RawJob, description: str, extraction: Extraction, seen_at: datetime) -> dict[str, Any]:
    f = extraction.facts
    row = {
        "job_id": job.job_id,
        "provider": job.provider,
        "source_job_id": job.source_job_id,
        "company_key": job.company_key,
        "company": job.company,
        "job_title": job.title,
        "location": job.location,
        "city": f.city,
        "cities": f.cities,
        "description": shown_description(job, description),
        "apply_url": job.url,
        "posted_at": job.posted_at.isoformat() if job.posted_at else None,
        "department": job.department,
        "employment_type": job.employment_type,
        "content_hash": content_hash(description),
        "dedup_key": dedup_key(job.company, job.title, f.city),
        "last_seen_at": seen_at.isoformat(),
    }
    row.update(enriched_fields(extraction))
    return row


class JobStore:
    def __init__(self, client, table: str = "jobs", sleep: Callable[[float], None] = time.sleep):
        self.client = client
        self.table = table
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings) -> "JobStore":
        if not settings.supabase_url or not settings.supabase_key:
            raise StoreError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set")
        from supabase import create_client
        return cls(create_client(settings.supabase_url, settings.supabase_key), settings.jobs_table)

    def _run(self, what: str, fn: Callable[[], Any]) -> Any:
        last: Exception | None = None
        for attempt in range(1, WRITE_ATTEMPTS + 1):
            try:
                return fn()
            except Exception as e:  # noqa: BLE001 - re-raised below as StoreError
                last = e
                if attempt < WRITE_ATTEMPTS:
                    delay = 2.0 * attempt
                    log.warning("%s failed (attempt %d/%d): %s; retrying in %.0fs",
                                what, attempt, WRITE_ATTEMPTS, e, delay)
                    self._sleep(delay)
        raise StoreError(f"{what} failed after {WRITE_ATTEMPTS} attempts: {last}") from last

    # ---- reads ----
    def existing_ids(self, job_ids: list[str]) -> set[str]:
        """Which of these job ids are already stored. Queries only these ids, not the whole table."""
        found: set[str] = set()
        for chunk in _chunks(sorted(set(job_ids))):
            resp = self._run("existing_ids", lambda c=chunk: self.client.table(self.table)
                             .select("job_id").in_("job_id", c).execute())
            found.update(row["job_id"] for row in resp.data or [])
        return found

    def active_by_dedup_key(self, keys: list[str]) -> dict[str, str]:
        """dedup_key -> job_id for active, canonical jobs with these keys."""
        out: dict[str, str] = {}
        for chunk in _chunks(sorted(set(keys))):
            resp = self._run("active_by_dedup_key", lambda c=chunk: self.client.table(self.table)
                             .select("job_id, dedup_key").in_("dedup_key", c)
                             .eq("is_active", True).is_("duplicate_of", "null").execute())
            for row in resp.data or []:
                out.setdefault(row["dedup_key"], row["job_id"])
        return out

    # ---- writes ----
    def save(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        self._run(f"save {len(rows)} jobs", lambda: self.client.table(self.table)
                  .upsert(rows, on_conflict="job_id").execute())
        log.info("Saved %d jobs", len(rows))

    def pending_ids(self, job_ids: list[str]) -> set[str]:
        """Which of these stored jobs are still waiting for the AI."""
        found: set[str] = set()
        for chunk in _chunks(sorted(set(job_ids))):
            resp = self._run("pending_ids", lambda c=chunk: self.client.table(self.table)
                             .select("job_id").in_("job_id", c).eq("job_state", PENDING_AI).execute())
            found.update(row["job_id"] for row in resp.data or [])
        return found

    def pending_jobs(self, limit: int, since: datetime, skip_providers: Iterable[str] = ()) -> list[dict[str, Any]]:
        """Pending jobs first stored after `since`, newest first, with what enrichment needs."""
        q = (self.client.table(self.table)
             .select("job_id, provider, source_job_id, company, job_title, location, description, "
                     "apply_url, posted_at, department, employment_type")
             .eq("job_state", PENDING_AI).gte("scraped_at", since.isoformat()))
        skip = sorted(set(skip_providers))
        if skip:
            q = q.not_.in_("provider", skip)
        resp = self._run("pending_jobs", lambda: q.order("scraped_at", desc=True).limit(limit).execute())
        return list(resp.data or [])

    def update_enriched(self, job_id: str, fields: dict[str, Any]) -> None:
        """Write the AI's results to a stored pending job (and show it, if read)."""
        self._run(f"update {job_id}", lambda: self.client.table(self.table)
                  .update(fields).eq("job_id", job_id).eq("job_state", PENDING_AI).execute())

    def mark_seen(self, job_ids: list[str], seen_at: datetime) -> None:
        """Record that these jobs are still listed. Reopens jobs that had been closed
        (missing from a feed for a while), but never ones expired for age."""
        for chunk in _chunks(sorted(set(job_ids))):
            self._run("mark_seen", lambda c=chunk: self.client.table(self.table)
                      .update({"last_seen_at": seen_at.isoformat(), "is_active": True, "closed_at": None})
                      .in_("job_id", c)
                      # job_state is NULL on most open rows; NOT IN alone would skip them.
                      # Pending jobs stay hidden until the AI has read them.
                      .or_(f"job_state.is.null,job_state.not.in.(expired,{PENDING_AI})")
                      .execute())

    def close_missing(self, provider: str, company_key: str, run_started: datetime) -> int:
        """Soft-close jobs of one board that were not in this run's complete feed.

        Rows are kept (is_active=false), so users' saved and applied jobs stay intact.
        """
        resp = self._run("close_missing", lambda: self.client.table(self.table)
                         .update({"is_active": False, "job_state": "closed", "closed_at": now_utc().isoformat()})
                         .eq("provider", provider).eq("company_key", company_key)
                         .or_(f"is_active.eq.true,job_state.eq.{PENDING_AI}")
                         .lt("last_seen_at", run_started.isoformat())
                         .execute())
        closed = len(resp.data or [])
        if closed:
            log.info("%s/%s: closed %d jobs no longer listed", provider, company_key, closed)
        return closed

    def add_discovered_skills(self, skills: list[tuple[str, float, str | None]]) -> int:
        """Save skills the AI found that the `skills` table doesn't have yet,
        as "llm_extracted", so the next run's rule matcher (and the app's skill
        suggestions) know them. Existing names are left alone. Best-effort."""
        if not skills:
            return 0
        rows = [{
            "skill_name": name,
            "category": "discovered",
            "source": "llm",
            "confidence_score": max(0, min(100, round(conf * 100))),
            "validation_status": "llm_extracted",
            "discovered_from_job_id": job_id,
        } for name, conf, job_id in skills]
        try:
            for chunk in _chunks(rows):
                self.client.table("skills").upsert(chunk, on_conflict="skill_name", ignore_duplicates=True).execute()
        except Exception as e:  # noqa: BLE001
            log.warning("Could not save discovered skills: %s", e)
            return 0
        log.info("Saved %d new skill(s) found by the AI to the skills table", len(rows))
        return len(rows)

    def record_run(self, summary: dict[str, Any]) -> None:
        """Best-effort run log for monitoring. Failure here does not fail the run."""
        try:
            self.client.table("ingest_runs").insert(summary).execute()
        except Exception as e:  # noqa: BLE001
            log.warning("Could not record ingest run summary: %s", e)
