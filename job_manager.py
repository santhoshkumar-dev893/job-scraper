"""
Daily job housekeeping. Only soft-closes jobs (is_active=false); rows are never
deleted, so users' saved and applied jobs and their scores stay intact.

- ATS jobs (greenhouse, lever, ashby) are closed by the ingest run itself when
  they disappear from the company's feed. As a safety net, any ATS job not seen
  in a feed for JOB_UNSEEN_DAYS is closed here too (for example, if a board was
  removed from companies.json).
- Jobs from sources without a complete feed (adzuna, and legacy linkedin /
  careers_future rows) expire JOB_EXPIRY_DAYS after they were scraped.
- Freshness: any job posted more than JOB_FRESH_DAYS ago (7 by default) is
  expired, whatever its source; with no posted date, the day we first saw it
  counts. Expired jobs are never reopened by the ingest, so the app (which only
  reads is_active rows) stops showing and scoring them.
- Jobs a user has applied to, or is interviewing for, are never expired.

Any database error makes the script exit non-zero, so the workflow shows it.
"""
from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

log = logging.getLogger("job_manager")

TABLE = "jobs"
JOB_EXPIRY_DAYS = int(os.environ.get("JOB_EXPIRY_DAYS") or 30)
JOB_UNSEEN_DAYS = int(os.environ.get("JOB_UNSEEN_DAYS") or 7)
JOB_FRESH_DAYS = int(os.environ.get("JOB_FRESH_DAYS") or 7)
PROTECTED_STATUSES = ["applied", "offer", "interviewing"]
FEED_PROVIDERS = ["greenhouse", "lever", "ashby", "workday"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _close_query(client, state: str):
    """An UPDATE that soft-closes active, unprotected jobs. Filters go after .update()."""
    protected = ",".join(PROTECTED_STATUSES)
    return (client.table(TABLE)
            .update({"is_active": False, "job_state": state, "closed_at": _now().isoformat()})
            .eq("is_active", True)
            # NOT IN alone would skip rows whose status is NULL, so allow those explicitly.
            .or_(f"status.is.null,status.not.in.({protected})"))


def close_unseen_feed_jobs(client) -> int:
    cutoff = (_now() - timedelta(days=JOB_UNSEEN_DAYS)).isoformat()
    resp = (_close_query(client, "closed")
            .in_("provider", FEED_PROVIDERS)
            .lt("last_seen_at", cutoff)
            .execute())
    n = len(resp.data or [])
    log.info("Closed %d feed jobs not seen for %d days", n, JOB_UNSEEN_DAYS)
    return n


def expire_old_search_jobs(client) -> int:
    cutoff = (_now() - timedelta(days=JOB_EXPIRY_DAYS)).isoformat()
    resp = (_close_query(client, "expired")
            .not_.in_("provider", FEED_PROVIDERS)
            .lt("scraped_at", cutoff)
            .execute())
    n = len(resp.data or [])
    log.info("Expired %d non-feed jobs older than %d days", n, JOB_EXPIRY_DAYS)
    return n


def expire_stale_jobs(client) -> int:
    """Freshness: close jobs posted (or, with no posted date, first seen) too long ago."""
    cutoff = (_now() - timedelta(days=JOB_FRESH_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    resp = (_close_query(client, "expired")
            .or_(f"posted_at.lt.{cutoff},and(posted_at.is.null,scraped_at.lt.{cutoff})")
            .execute())
    n = len(resp.data or [])
    log.info("Expired %d jobs posted more than %d days ago", n, JOB_FRESH_DAYS)
    return n


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        log.error("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set")
        return 2
    from supabase import create_client
    client = create_client(url, key)
    try:
        close_unseen_feed_jobs(client)
        expire_stale_jobs(client)
        expire_old_search_jobs(client)
    except Exception:  # noqa: BLE001 - report and fail the run
        log.exception("Job housekeeping failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
