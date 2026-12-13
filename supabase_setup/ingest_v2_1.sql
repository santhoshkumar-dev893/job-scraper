-- Ingest v2.1: record why LLM enrichment was turned off during a run.
-- Run after ingest_v2.sql. Safe to run more than once.
ALTER TABLE public.ingest_runs ADD COLUMN IF NOT EXISTS llm_disabled_reason text;
