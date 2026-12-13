-- Freshness (Dec 2026): count of listed jobs dropped for being posted more than
-- JOB_FRESH_DAYS ago. Safe to run twice.
ALTER TABLE public.ingest_runs ADD COLUMN IF NOT EXISTS jobs_filtered_stale integer NOT NULL DEFAULT 0;
