-- ingest v2.5 (Dec 2026): Gemini reads every job.
-- Run once in the Supabase SQL Editor (safe to re-run).
--
-- New job facts for whole-resume scoring, and the "pending_ai" state: a job the
-- AI has not read yet is saved with is_active = false and job_state = 'pending_ai'
-- (hidden from the app) until `python -m ingest enrich-pending` reads it.

ALTER TABLE public.jobs
    ADD COLUMN IF NOT EXISTS job_function   text,     -- e.g. Accounting, Field sales, Nursing
    ADD COLUMN IF NOT EXISTS job_domain     text,     -- employer's industry, e.g. Banking, Hospital
    ADD COLUMN IF NOT EXISTS seniority      text,     -- entry|junior|mid|senior|lead|manager|executive
    ADD COLUMN IF NOT EXISTS shift          text,     -- day|night|rotational|flexible
    ADD COLUMN IF NOT EXISTS qualifications jsonb NOT NULL DEFAULT '[]'::jsonb;  -- [{name, required, evidence}]

CREATE INDEX IF NOT EXISTS jobs_pending_ai_idx
    ON public.jobs (scraped_at DESC) WHERE job_state = 'pending_ai';

ALTER TABLE public.ingest_runs
    ADD COLUMN IF NOT EXISTS jobs_pending_ai   integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS jobs_ai_caught_up integer NOT NULL DEFAULT 0;
