# Job ingest

`python -m ingest run` fetches open jobs, extracts what SetuHire scores on, and
stores them in the Supabase `jobs` table.

## Sources

| Source | What it is | Complete feed? | Setup |
| --- | --- | --- | --- |
| Greenhouse | Public job-board API (`boards-api.greenhouse.io/v1/boards/<slug>/jobs`) | Yes | Add the company to `ingest/companies.json` |
| Lever | Public postings API (`api.lever.co/v0/postings/<slug>`) | Yes | Same |
| Ashby | Public job-board API (`api.ashbyhq.com/posting-api/job-board/<slug>`) | Yes | Same |
| Adzuna | Licensed job search API with India coverage | No (search results) | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` |

These APIs exist so that job aggregators can read and share postings. Every
stored job keeps its `apply_url`, which the app must show so applicants go to
the original posting. Adzuna's terms also require their attribution; check the
current terms before launch.

Only jobs located in India are kept (`INGEST_COUNTRIES`). Postings with several
locations are kept if any of them is in India.

Every kind of job is kept (accounts, sales, nursing, teaching, civil, IT...).
Adzuna is asked for **all new jobs in each city** (`ADZUNA_QUERIES=all`, up to
`ADZUNA_MAX_PAGES` pages of 50) and its category ("Accounting & Finance",
"Teaching") is saved as the job's `department`. Set `ADZUNA_QUERIES` to
keywords ("accountant,nurse") to narrow it, or `INGEST_ROLE_FILTER=tech`
(`ingest/roles.py`) to keep only tech, data and product roles again.

LinkedIn and CareersFuture scraping were removed: LinkedIn's terms forbid
scraping, and CareersFuture is Singapore-only.

## What is extracted

Cheapest first. The LLM is only called for what rules cannot find.

1. **Structured source fields.** Salary (Lever, Ashby, Adzuna; converted to ₹ LPA when in INR), workplace type, locations, posted date, department.
2. **Rules** (`ingest/rules.py`). CTC ("₹25-35 LPA", "INR 12,00,000 - 18,00,000", "upto 40 LPA"), experience ("5-8 years", "5+ yrs"), notice period, work mode, canonical city, and each skill's requirement level from the section it appears in ("Requirements" vs "Nice to have") or words on its line ("must", "good to have").
3. **spaCy** dictionary match against the `skills` table.
4. **One LLM call** (Fireworks via LiteLLM), only when no skills were found, more than 30% of skills have no level, or there is no experience range. Missing CTC alone does not trigger a call, because most posts don't state it. The call asks only for the missing facts, uses a JSON schema, and every skill and fact must quote evidence that really appears in the posting.

LLM results are cached in `job_extractions` by a hash of the description, model and
prompt version. The scorer (`job_scorer.py`) uses the same cache, so a posting
is sent to the LLM once, not once per user. `INGEST_LLM_MAX_CALLS_PER_RUN`
caps spend per run.

Stored per job: `skills` (names, for existing readers), `skills_detail`
(name, category, requirement, confidence, sources, evidence), `ctc_min_lpa`,
`ctc_max_lpa`, `exp_min_years`, `exp_max_years`, `notice_period_days`,
`work_mode`, `city`, `cities`, `apply_url`, `extraction_status`,
`extraction_model`, `extraction_version`.

## Reliability

- **No silent failures.** Database errors are retried three times, then stop the run with exit code 2. If more than half the sources fail (`INGEST_MAX_SOURCE_FAILURE_RATIO`), the run exits 1. The scheduled workflow opens a GitHub issue on failure. A board slug that returns 404 is reported but does not fail the run.
- **Small batches.** New jobs are saved every `INGEST_SAVE_BATCH_SIZE` (10), so a crash loses at most one batch.
- **Dedup.** Job ids are `<provider>:<source id>`, unique per source. Only the ids in the current feed are looked up, not the whole table. The same company, title and city from a second source is stored with `duplicate_of` pointing at the first; the app should filter `duplicate_of IS NULL`.
- **Freshness.** Search results (Adzuna) posted more than `JOB_FRESH_DAYS` (7) days ago are never saved, and `job_manager.py` expires stored ones every night. Company-board jobs are proven open by each day's feed, so they stay while listed, up to `JOB_BOARD_MAX_DAYS` (30) (no posted date: the day we first saw it counts). Expired jobs are not reopened even if a feed still lists them. The app only reads `is_active` rows, so they stop being shown and scored. Run `supabase_setup/ingest_v2_4.sql` (adds `ingest_runs.jobs_filtered_stale`).
- **Liveness.** After each complete ATS feed, that board's jobs not in the feed are soft-closed (`is_active=false`, `closed_at`). `job_manager.py` closes feed jobs unseen for 7 days and expires Adzuna results after 30 days. Nothing is deleted, so saved and applied jobs keep working.
- **Polite HTTP.** Honest user agent (`INGEST_USER_AGENT`; include a contact URL), at least 1 second between requests to the same host, backoff on 429/5xx honouring `Retry-After`.
- **LLM failures.** Errors are logged with their status and message (keys masked). A bad key, unknown model or billing error turns the LLM off for the rest of the run, as do 5 failures in a row; jobs are still saved with rule-based results and `extraction_status = llm_failed` / `llm_disabled`. If a model rejects JSON-schema output, the extractor falls back to plain JSON mode.
- **Run log.** Each run writes counts to `ingest_runs` (jobs found, saved, closed, LLM calls, cache hits, errors) for monitoring.

## Choosing the LLM

Set `LLM_MODEL` (repository variable, or `.env` locally) and the matching key. The key is picked from the model's provider prefix.

| Provider | `LLM_MODEL` example | Key secret |
| --- | --- | --- |
| Fireworks | `fireworks_ai/accounts/fireworks/models/glm-5p3-flash` | `FIREWORKS_API_KEY` |
| Anthropic (Claude) | `anthropic/claude-haiku-5-5` | `ANTHROPIC_API_KEY` |
| Google Gemini | `gemini/gemini-3.5-flash-lite` | `GEMINI_API_KEY` |

The default is `gemini/gemini-3.5-flash-lite` on Google's free tier, for development. On Gemini the extractor uses JSON mode with thinking turned off, waits 7 seconds between calls (`LLM_MIN_INTERVAL_SECONDS`) to stay under the per-minute limit, and stops calling for the rest of the run when the daily quota is used up. `INGEST_LLM_MAX_CALLS_PER_RUN` defaults to 100. Free-tier requests may be used by Google to improve its models: job posts are public, but never send users' resumes or personal data to a free tier. Switch to a paid model for production.

Use a small, fast model: the task is extraction, not writing. See `.env.example`. Check that the key works with `python -m ingest test-llm`.

## Commands

```bash
python -m ingest run                         # full run
python -m ingest run --dry-run               # no database, print what would be saved
python -m ingest run --source ats --company Sprinto --limit 5
python -m ingest check-companies             # verify every board slug
python -m ingest test-llm                     # one LLM call; prints the exact error if it fails
pytest                                       # unit tests (no network, no database)
```

## Adding companies

Find the company's careers page. If it links to `boards.greenhouse.io/<slug>`,
`jobs.lever.co/<slug>` or `jobs.ashbyhq.com/<slug>`, add
`{"name": "...", "ats": "...", "slug": "..."}` to `ingest/companies.json` and
run `python -m ingest check-companies`. Most entries in the starter list are
marked `"verified": false` and need this check.
