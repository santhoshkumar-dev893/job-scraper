-- Ingest v2.2: count jobs dropped by the tech/product role filter.
-- Run after ingest_v2_1.sql. Safe to run more than once.
ALTER TABLE public.ingest_runs ADD COLUMN IF NOT EXISTS jobs_filtered_role integer;
