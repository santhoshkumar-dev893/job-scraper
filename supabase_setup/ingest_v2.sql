-- =====================================================================
-- Ingest v2: legal sources (ATS feeds + Adzuna), structured facts,
-- soft closes, cross-source dedup, LLM extraction cache, run log.
--
-- Safe to run more than once. Run it in the Supabase SQL editor before
-- the first `python -m ingest run`.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. New columns on jobs
-- ---------------------------------------------------------------------
ALTER TABLE public.jobs
    ADD COLUMN IF NOT EXISTS source_job_id       text,
    ADD COLUMN IF NOT EXISTS company_key         text,          -- ATS board slug; used to close jobs that leave the feed
    ADD COLUMN IF NOT EXISTS apply_url           text,          -- link to the original posting (always show it)
    ADD COLUMN IF NOT EXISTS city                text,          -- canonical Indian city, e.g. 'Bengaluru'
    ADD COLUMN IF NOT EXISTS cities              text[],
    ADD COLUMN IF NOT EXISTS work_mode           text CHECK (work_mode IS NULL OR work_mode IN ('remote', 'hybrid', 'onsite')),
    ADD COLUMN IF NOT EXISTS department          text,
    ADD COLUMN IF NOT EXISTS employment_type     text,
    ADD COLUMN IF NOT EXISTS ctc_min_lpa         numeric(7,2),
    ADD COLUMN IF NOT EXISTS ctc_max_lpa         numeric(7,2),
    ADD COLUMN IF NOT EXISTS exp_min_years       numeric(4,1),
    ADD COLUMN IF NOT EXISTS exp_max_years       numeric(4,1),
    ADD COLUMN IF NOT EXISTS notice_period_days  smallint,
    ADD COLUMN IF NOT EXISTS skills              jsonb,         -- list of skill names (existing readers use this)
    ADD COLUMN IF NOT EXISTS skills_detail       jsonb,         -- [{name, category, requirement, confidence, sources, evidence}]
    ADD COLUMN IF NOT EXISTS extraction_status   text,          -- rules_only | llm_ok | llm_partial | llm_failed | llm_skipped | llm_disabled | cached
    ADD COLUMN IF NOT EXISTS extraction_model    text,
    ADD COLUMN IF NOT EXISTS extraction_version  text,
    ADD COLUMN IF NOT EXISTS content_hash        text,
    ADD COLUMN IF NOT EXISTS dedup_key           text,          -- company + title + city; same job on two sources
    ADD COLUMN IF NOT EXISTS duplicate_of        text REFERENCES public.jobs(job_id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS last_seen_at        timestamp with time zone,
    ADD COLUMN IF NOT EXISTS closed_at           timestamp with time zone;

COMMENT ON COLUMN public.jobs.job_id IS 'Primary key. New sources use "<provider>:<source id>", e.g. "greenhouse:4012345". Legacy LinkedIn rows keep the bare numeric id.';
COMMENT ON COLUMN public.jobs.duplicate_of IS 'Set when the same company/title/city was already listed by another source. Hide these in the app: WHERE duplicate_of IS NULL.';

-- Existing rows: treat scrape time as last seen, so housekeeping ages them correctly.
UPDATE public.jobs SET last_seen_at = COALESCE(last_seen_at, scraped_at) WHERE last_seen_at IS NULL;

-- ---------------------------------------------------------------------
-- 2. Constraints and indexes
-- ---------------------------------------------------------------------
CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_provider_source_job_id
    ON public.jobs (provider, source_job_id) WHERE source_job_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_jobs_dedup_key_active   ON public.jobs (dedup_key) WHERE is_active AND duplicate_of IS NULL;
CREATE INDEX IF NOT EXISTS idx_jobs_board_active       ON public.jobs (provider, company_key, last_seen_at) WHERE is_active;
CREATE INDEX IF NOT EXISTS idx_jobs_last_seen_at       ON public.jobs (last_seen_at);
CREATE INDEX IF NOT EXISTS idx_jobs_city_active        ON public.jobs (city) WHERE is_active;
CREATE INDEX IF NOT EXISTS idx_jobs_content_hash       ON public.jobs (content_hash);

-- ---------------------------------------------------------------------
-- 3. LLM extraction cache (one LLM call per distinct description)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.job_extractions (
    cache_key   text PRIMARY KEY,                  -- sha256(version, model, known skills, description)
    result      jsonb NOT NULL,
    model       text,
    version     text,
    created_at  timestamp with time zone NOT NULL DEFAULT now()
);
-- Only the service role (ingest, scoring) touches this table; RLS with no policies blocks everyone else.
ALTER TABLE public.job_extractions ENABLE ROW LEVEL SECURITY;

-- ---------------------------------------------------------------------
-- 4. Run log for monitoring
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ingest_runs (
    id                        bigserial PRIMARY KEY,
    started_at                timestamp with time zone,
    finished_at               timestamp with time zone,
    units                     integer,
    units_failed              integer,
    units_not_found           integer,
    jobs_listed               integer,
    jobs_existing             integer,
    jobs_new_saved            integer,
    jobs_new_skipped_cap      integer,
    jobs_duplicates           integer,
    jobs_closed               integer,
    llm_calls                 integer,
    llm_cache_hits            integer,
    llm_skipped_rules_enough  integer,
    llm_skipped_budget        integer,
    llm_failed                integer,
    errors                    jsonb,
    aborted                   text
);
ALTER TABLE public.ingest_runs ENABLE ROW LEVEL SECURITY;
