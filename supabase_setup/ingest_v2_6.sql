-- Dec 15 2026: free-tier AI limit. New jobs the AI could not read because of
-- the day's limit (requests, time, quota) are not saved; the run counts them.
ALTER TABLE public.ingest_runs
    ADD COLUMN IF NOT EXISTS jobs_skipped_ai_limit integer NOT NULL DEFAULT 0;
