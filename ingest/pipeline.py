"""
The ingest run: fetch from every source, store new jobs, refresh existing ones,
and soft-close jobs that left a complete feed.

New jobs are saved in small batches as they are enriched, so a crash or timeout
midway loses at most one batch.
"""
from __future__ import annotations

import html
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Iterable

from ingest.enrich import Enricher
from ingest.models import RawJob
from ingest.sources.base import FetchResult, Source
from ingest.store import JobStore, StoreError, enriched_fields, now_utc, to_row

log = logging.getLogger(__name__)


# Sources whose results never say when a job closes (see job_manager.FEED_PROVIDERS).
SEARCH_PROVIDERS = {"adzuna"}


@dataclass
class RunSummary:
    started_at: str = ""
    finished_at: str = ""
    units: int = 0                 # boards or queries fetched
    units_failed: int = 0
    units_not_found: int = 0
    jobs_listed: int = 0
    jobs_filtered_role: int = 0    # listed but not a target role (never enriched or saved)
    jobs_filtered_stale: int = 0   # posted more than fresh_days ago (never enriched, saved or reopened)
    jobs_existing: int = 0
    jobs_new_saved: int = 0
    jobs_new_skipped_cap: int = 0
    jobs_duplicates: int = 0
    jobs_closed: int = 0
    jobs_pending_ai: int = 0       # saved hidden: the AI has not read them yet
    jobs_ai_caught_up: int = 0     # stored pending jobs the AI read in this run (now shown)
    jobs_skipped_ai_limit: int = 0 # new jobs not saved: over the day's AI limit (seen again tomorrow)
    llm_calls: int = 0
    llm_cache_hits: int = 0
    llm_skipped_rules_enough: int = 0
    llm_skipped_budget: int = 0
    llm_failed: int = 0
    llm_disabled_reason: str | None = None
    errors: list[str] = field(default_factory=list)
    aborted: str | None = None

    def failure_ratio(self) -> float:
        reachable = self.units - self.units_not_found
        return self.units_failed / reachable if reachable > 0 else 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["errors"] = d["errors"][:50]
        return d


class Pipeline:
    def __init__(self, sources: Iterable[Source], enricher: Enricher, store: JobStore | None,
                 save_batch_size: int = 10, max_new_jobs: int = 500, dry_run: bool = False,
                 role_filter: Callable[[RawJob], bool] | None = None, fresh_days: int | None = 7,
                 board_max_days: int | None = 30, workers: int = 1, search_units: int = 0):
        self.sources = list(sources)
        self.enricher = enricher
        self.store = store
        self.batch_size = max(1, save_batch_size)
        self.max_new = max_new_jobs
        self.dry_run = dry_run or store is None
        self.role_filter = role_filter
        self.fresh_days = fresh_days
        self.board_max_days = board_max_days
        self.workers = max(1, workers)
        self._pool: ThreadPoolExecutor | None = None
        # Search queries (Adzuna city x keyword) still to come share what is left
        # of the AI budget after company boards (fetched first) have used theirs.
        self.search_units = search_units
        self._search_done = 0
        self.summary = RunSummary()
        self._run_started: datetime | None = None
        # dedup_key -> job_id for jobs stored in this run (catches cross-source repeats within a run)
        self._run_dedup: dict[str, str] = {}
        self._seen_job_ids: set[str] = set()

    # ------------------------------------------------------------------ #
    def run(self) -> RunSummary:
        self._run_started = now_utc()
        self.summary.started_at = self._run_started.isoformat()
        self._pool = ThreadPoolExecutor(self.workers) if self.workers > 1 else None
        try:
            for source in self.sources:
                for result in source.fetch():
                    self._handle(result)
        except StoreError as e:
            # Database failures stop the run: continuing would only fetch jobs we can't save.
            log.error("Aborting ingest run: %s", e)
            self.summary.aborted = str(e)
        finally:
            st = self.enricher.stats
            self.summary.llm_calls = st.llm_calls
            self.summary.llm_cache_hits = st.llm_cache_hits
            self.summary.llm_skipped_rules_enough = st.llm_skipped_rules_enough
            self.summary.llm_skipped_budget = st.llm_skipped_budget
            self.summary.llm_failed = st.llm_failed
            self.summary.llm_disabled_reason = st.llm_disabled_reason
            if self._pool is not None:
                self._pool.shutdown(wait=True)
            self.summary.finished_at = now_utc().isoformat()
            if self.store and not self.dry_run:
                self.store.add_discovered_skills(list(self.enricher.discovered.values()))
                self.store.record_run(self.summary.to_dict())
            elif self.enricher.discovered:
                log.info("[dry-run] would add %d new skill(s): %s", len(self.enricher.discovered),
                         ", ".join(sorted(n for n, _, _ in self.enricher.discovered.values())[:20]))
        return self.summary

    # ------------------------------------------------------------------ #
    def _handle(self, result: FetchResult) -> None:
        s = self.summary
        s.units += 1
        share = self._search_share(result)
        if result.not_found:
            s.units_not_found += 1
            s.errors.append(f"{result.provider}/{result.key}: board not found")
            return
        if not result.ok:
            s.units_failed += 1
            s.errors.append(f"{result.provider}/{result.key}: {result.error}")
            if not result.jobs:
                return

        jobs: list[RawJob] = []
        for job in result.jobs:
            job.title = html.unescape(job.title or "").strip()
            job.company = html.unescape(job.company or "").strip()
            if job.job_id in self._seen_job_ids or not job.title or not job.url:
                continue
            self._seen_job_ids.add(job.job_id)
            jobs.append(job)
        s.jobs_listed += len(jobs)
        if self.role_filter is not None:
            # Dropped jobs are not marked seen, so ones stored by earlier runs get
            # soft-closed below when the feed is complete.
            kept = [j for j in jobs if self.role_filter(j)]
            s.jobs_filtered_role += len(jobs) - len(kept)
            jobs = kept
        max_days = self.fresh_days if result.provider in SEARCH_PROVIDERS else self.board_max_days
        if max_days:
            # Freshness: an old posting is dropped before the known/new split, so a
            # stored copy is neither reopened (mark_seen) nor kept open; it closes
            # with the rest of the board's missing jobs, or in job_manager.py.
            # Company boards prove a job is still open every day, so they get
            # board_max_days; search results (no closing signal) get fresh_days.
            cutoff = now_utc() - timedelta(days=max_days)
            fresh = [j for j in jobs if j.posted_at is None or j.posted_at >= cutoff]
            s.jobs_filtered_stale += len(jobs) - len(fresh)
            jobs = fresh
        if not jobs:
            if result.complete and result.ok:
                self._close_missing(result)
            return

        existing = self.store.existing_ids([j.job_id for j in jobs]) if not self.dry_run else set()
        s.jobs_existing += len(existing)
        if existing and not self.dry_run:
            self.store.mark_seen(sorted(existing), now_utc())
            if self.enricher.llm_only:
                self._catch_up([j for j in jobs if j.job_id in existing])

        new_jobs = [j for j in jobs if j.job_id not in existing]
        room = max(0, self.max_new - s.jobs_new_saved)
        if len(new_jobs) > room:
            s.jobs_new_skipped_cap += len(new_jobs) - room
            new_jobs = new_jobs[:room]
        if self.enricher.llm_only and share is None:
            # Don't start batches the budget can't pay for: keep full batches of
            # the first jobs instead of letting parallel workers race for requests.
            share = self.enricher.remaining_jobs()
        if share is not None and len(new_jobs) > share:
            # Newest first, so the freshest jobs get the AI's attention.
            new_jobs.sort(key=lambda j: j.posted_at.timestamp() if j.posted_at else 0, reverse=True)
            s.jobs_skipped_ai_limit += len(new_jobs) - share
            new_jobs = new_jobs[:share]

        buffer: list[dict] = []
        for job, (description, extraction) in zip(new_jobs, self._enrich_all(new_jobs)):
            if not description:
                log.warning("Skipping %s: empty description", job.job_id)
                continue
            if extraction.over_limit:
                s.jobs_skipped_ai_limit += 1
                continue
            if extraction.pending:
                s.jobs_pending_ai += 1
            buffer.append(to_row(job, description, extraction, now_utc()))
            if len(buffer) >= self.batch_size:
                self._flush(buffer)
                buffer = []
        self._flush(buffer)

        if result.complete and result.ok:
            self._close_missing(result)

    def _search_share(self, result: FetchResult) -> int | None:
        """How many new jobs this search query may send to the AI: an even share
        of what is left, so one city doesn't use the whole day's limit."""
        if (result.provider not in SEARCH_PROVIDERS or not self.search_units
                or not self.enricher.llm_only):
            return None
        left_units = max(1, self.search_units - self._search_done)
        self._search_done += 1
        remaining = self.enricher.remaining_jobs()
        return None if remaining is None else remaining // left_units

    def _enrich_all(self, jobs: list[RawJob]):
        """Enrich jobs, in parallel when workers > 1, several per AI request in
        Gemini-only mode. Results come back in order."""
        size = self.enricher.batch_size if self.enricher.llm_only else 1
        if size > 1 and len(jobs) > 1:
            chunks = [jobs[i:i + size] for i in range(0, len(jobs), size)]
            mapper = self._pool.map if self._pool is not None and len(chunks) > 1 else map
            return (pair for batch in mapper(self.enricher.enrich_batch, chunks) for pair in batch)
        if self._pool is None or len(jobs) < 2:
            return (self.enricher.enrich(j) for j in jobs)
        return self._pool.map(self.enricher.enrich, jobs)

    def _catch_up(self, listed: list[RawJob]) -> None:
        """Stored jobs still waiting for the AI that the source listed again:
        read them now (the source gave us the full description) and show them."""
        pending = self.store.pending_ids([j.job_id for j in listed])
        jobs = [j for j in listed if j.job_id in pending]
        for job, (_, extraction) in zip(jobs, self._enrich_all(jobs)):
            if not extraction.pending:
                self.store.update_enriched(job.job_id, enriched_fields(extraction))
                self.summary.jobs_ai_caught_up += 1

    def _flush(self, rows: list[dict]) -> None:
        if not rows:
            return
        keys = [r["dedup_key"] for r in rows]
        stored = self.store.active_by_dedup_key(keys) if not self.dry_run else {}
        for r in rows:
            canonical = stored.get(r["dedup_key"]) or self._run_dedup.get(r["dedup_key"])
            if canonical and canonical != r["job_id"]:
                # Same company, title and city already listed by another source.
                # Keep the row (it has its own apply link) but point it at the first one.
                r["duplicate_of"] = canonical
                self.summary.jobs_duplicates += 1
            else:
                self._run_dedup.setdefault(r["dedup_key"], r["job_id"])
        if self.dry_run:
            for r in rows:
                log.info("[dry-run] would save %s | %s | %s | ctc=%s-%s exp=%s-%s | %d skills | %s",
                         r["job_id"], r["company"], r["job_title"], r["ctc_min_lpa"], r["ctc_max_lpa"],
                         r["exp_min_years"], r["exp_max_years"], len(r["skills"]), r["extraction_status"])
        else:
            self.store.save(rows)
        self.summary.jobs_new_saved += len(rows)

    def _close_missing(self, result: FetchResult) -> None:
        if self.dry_run or not self._run_started:
            return
        self.summary.jobs_closed += self.store.close_missing(result.provider, result.key, self._run_started)


def exit_code(summary: RunSummary, max_failure_ratio: float) -> int:
    """Non-zero when the run should show as failed in CI."""
    if summary.aborted:
        return 2
    reachable = summary.units - summary.units_not_found
    if summary.units > 0 and reachable == 0:
        return 1
    if summary.failure_ratio() > max_failure_ratio:
        return 1
    return 0
