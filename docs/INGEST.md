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

**Default since Dec 2026 (`INGEST_SKILLS_SOURCE=llm`): Gemini reads every job.**
A hand check of 50 jobs found the AI 96% correct on skills against 68% for the
dictionary, so the dictionary no longer finds skills.

1. **Structured source fields and rules** still give salary, experience, notice and work mode when the posting states them plainly ("₹25-35 LPA", "5+ yrs").
2. **The AI reads every job** and returns: skills with must-have or nice-to-have level, the facts rules left open, and the **job profile**: function (e.g. Accounting, Field sales, Nursing), domain (the employer's industry), seniority (entry … executive), shift, and qualifications (degree or licence, required or preferred). Every skill and qualification must quote a line that really appears in the posting.
3. The `skills` table is used only as a **name list**, so "ReactJS" and "React.js" are stored as one skill.

### Fitting the free tier: quality over quantity

Gemini 3.x Flash-Lite's free tier allows about **15 requests a minute and 500
a day** (the per-day limit is the real wall). So:

- **5 jobs per request** (`INGEST_LLM_BATCH_SIZE`). Each job sits in its own
  `JOB_<n>` block; evidence is checked against that job's own text, and a job
  the answer leaves out is asked about alone.
- **Trimmed text.** Before the AI reads a posting, `ingest.text.trim_for_ai`
  drops benefits, culture, equal-opportunity, privacy and how-to-apply
  sections and keeps only the first ~400 characters of "About us" (they name
  the industry). Lines are kept word for word; the full posting is still saved.
- **A daily cap.** The daily run uses at most `INGEST_LLM_MAX_CALLS_PER_RUN`
  requests (default 330, so up to ~1,650 jobs) and stops starting new ones after
  `INGEST_LLM_MAX_MINUTES` (default 30). The hourly catch-up uses at most
  `INGEST_PENDING_MAX_CALLS` (default 5) an hour. Together: under 450 a day.
- **Boards first, cities share the rest.** Company boards are read first. Each
  Adzuna city then gets an even share of what is left (newest jobs first), and
  a city that uses less leaves more for the next.
- **Over the limit = not saved.** New jobs the AI can't read today (budget, time
  limit, quota) are not saved; if they are still listed tomorrow they are read
  then. The run counts them in `ingest_runs.jobs_skipped_ai_limit`.
- **A failed call = saved hidden.** If a request fails (timeout, bad answer),
  its jobs are saved with `is_active = false` and `job_state = 'pending_ai'`,
  so the app neither shows nor scores them, and are read by
  `python -m ingest enrich-pending` (hourly, `enrich_pending.yml`) or by the
  next daily run when a board lists the job again (also covers Workday, whose
  text we don't store). Pending jobs not read within `JOB_FRESH_DAYS` expire.
- **Prompt caching.** The system prompt and schema come first and never change,
  so Gemini's automatic (implicit) caching can reuse them. That lowers the
  token cost on a paid key; it does not lower the request count.

Requests run on `INGEST_LLM_WORKERS` threads (default 4); `LLM_MIN_INTERVAL_SECONDS`
spaces all of them (4 s on Gemini's free tier = 15 a minute; set the repo
variable to `1` with billing on). With billing on, raise
`INGEST_LLM_MAX_CALLS_PER_RUN` to read every job.

`INGEST_SKILLS_SOURCE=rules` keeps the old mode below: rules, then the spaCy
dictionary, then one AI call only for gaps (no skills, more than 30% without a
level, or no experience range).

LLM results are cached in `job_extractions` by a hash of the description, model and
prompt version. The scorer (`job_scorer.py`) uses the same cache, so a posting
is sent to the LLM once, not once per user. `INGEST_LLM_MAX_CALLS_PER_RUN`
caps spend per run.

Stored per job: `skills` (names, for existing readers), `skills_detail`
(name, category, requirement, confidence, sources, evidence), `ctc_min_lpa`,
`ctc_max_lpa`, `exp_min_years`, `exp_max_years`, `notice_period_days`,
`work_mode`, `city`, `cities`, `apply_url`, `job_function`, `job_domain`,
`seniority`, `shift`, `qualifications`, `extraction_status`,
`extraction_model`, `extraction_version`. Run `supabase_setup/ingest_v2_5.sql`
for the profile columns.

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

The default is `gemini/gemini-3.5-flash-lite` on Google's free tier, for development. On Gemini the extractor uses JSON mode with thinking turned off, waits 4 seconds between calls (`LLM_MIN_INTERVAL_SECONDS`) to stay under the per-minute limit, and stops calling for the rest of the run when the daily quota is used up. `INGEST_LLM_MAX_CALLS_PER_RUN` (requests, 5 jobs each) defaults to 330. Free-tier requests may be used by Google to improve its models: job posts are public, but never send users' resumes or personal data to a free tier. Switch to a paid model for production.

Use a small, fast model: the task is extraction, not writing. See `.env.example`. Check that the key works with `python -m ingest test-llm`.

## Commands

```bash
python -m ingest run                         # full run
python -m ingest run --dry-run               # no database, print what would be saved
python -m ingest run --source ats --company Sprinto --limit 5
python -m ingest check-companies             # verify every board slug
python -m ingest enrich-pending --limit 500   # AI reads jobs saved hidden after a failed call (5 requests by default)
python -m ingest test-llm                     # one LLM call; prints the exact error if it fails
pytest                                       # unit tests (no network, no database)
```

## Adding companies

Find the company's careers page. If it links to `boards.greenhouse.io/<slug>`,
`jobs.lever.co/<slug>` or `jobs.ashbyhq.com/<slug>`, add
`{"name": "...", "ats": "...", "slug": "..."}` to `ingest/companies.json` and
run `python -m ingest check-companies`. Most entries in the starter list are
marked `"verified": false` and need this check.
