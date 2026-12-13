-- ingest_v2_3: AI-found skills get the status "llm_extracted" instead of "pending".
-- "pending" suggested a review step that doesn't exist; source = 'llm' already
-- says the AI found them. Safe to run twice.

ALTER TABLE public.skills DROP CONSTRAINT IF EXISTS valid_status;
ALTER TABLE public.skills ADD CONSTRAINT valid_status
  CHECK (validation_status = ANY (ARRAY['pending', 'llm_extracted', 'validated', 'rejected']));

UPDATE public.skills
SET validation_status = 'llm_extracted', updated_at = now()
WHERE source = 'llm' AND validation_status = 'pending';

ALTER TABLE public.skills ALTER COLUMN validation_status SET DEFAULT 'llm_extracted';
