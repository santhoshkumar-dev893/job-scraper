"""
Command line entry point.

    python -m ingest run                      # full daily run
    python -m ingest run --dry-run            # fetch and enrich, print, write nothing
    python -m ingest run --source ats --company razorpay --limit 5
    python -m ingest check-companies          # verify every board slug in companies.json
    python -m ingest check-companies --ats workday --all   # only Workday, including switched-off ones
    python -m ingest enrich-pending           # let the AI read jobs saved while it was unavailable
    python -m ingest test-llm                 # one LLM call, prints the exact error if it fails
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path

from ingest import settings as settings_mod
from datetime import timedelta

from ingest.enrich import LLM_ONLY, Enricher
from ingest.models import RawJob
from ingest.http import HttpClient
from ingest.pipeline import Pipeline, exit_code
from ingest.roles import tech_role_filter
from ingest.sources import load_companies
from ingest.sources.adzuna import AdzunaSource
from ingest.sources.ats import AtsSource
from ingest.store import LINK_ONLY_PROVIDERS, JobStore, enriched_fields, now_utc

log = logging.getLogger("ingest")

SEED_SQL = Path(__file__).resolve().parent.parent / "supabase_setup" / "seed_core_skills.sql"


def _offline_skills() -> tuple[list[str], dict[str, tuple[str, str]]]:
    """Skill vocabulary from the seed SQL file, for dry runs without a database."""
    names, lookup = [], {}
    if SEED_SQL.exists():
        for name, category in re.findall(r"\('((?:[^']|'')+)',\s*'([^']+)'", SEED_SQL.read_text(encoding="utf-8")):
            name = name.replace("''", "'")
            names.append(name)
            lookup[name.lower()] = (name, category)
    return names, lookup


def _skills_vocabulary(store: JobStore | None):
    if store is not None:
        from skills_manager import SkillManager
        manager = SkillManager(store.client)
        names = manager.get_all_skills()
        if names:
            return names, manager.build_canonical_lookup()
        log.warning("Skills table is empty; using the seed vocabulary")
    return _offline_skills()


def _build_llm(cfg):
    if not cfg.llm_enabled:
        log.info("LLM enrichment disabled (INGEST_LLM_ENABLED=false)")
        return None
    try:
        from extraction_cache import shared_cache
        from llm_skill_extractor import LLMSkillExtractor
        return LLMSkillExtractor(cache=shared_cache())
    except ValueError as e:
        log.warning("LLM enrichment disabled: %s", e)
        return None


def _sources(cfg, http: HttpClient, which: str, company: str | None):
    sources = []
    if which in ("all", "ats"):
        companies = load_companies(cfg.companies_file)
        if company:
            companies = [c for c in companies if c.slug.lower() == company.lower() or c.name.lower() == company.lower()]
            if not companies:
                raise SystemExit(f"No company {company!r} in {cfg.companies_file}")
        sources.append(AtsSource(http, companies, cfg.countries, cfg.user_agent))
    if which in ("all", "adzuna"):
        if cfg.adzuna_app_id and cfg.adzuna_app_key:
            sources.append(AdzunaSource(
                http, cfg.adzuna_app_id, cfg.adzuna_app_key, cfg.adzuna_country,
                cfg.adzuna_queries, cfg.adzuna_locations, cfg.countries,
                cfg.adzuna_max_days_old, cfg.adzuna_max_pages,
            ))
        elif which == "adzuna":
            raise SystemExit("ADZUNA_APP_ID and ADZUNA_APP_KEY must be set to use --source adzuna")
        else:
            log.info("Adzuna not configured (no ADZUNA_APP_ID/ADZUNA_APP_KEY); skipping")
    return sources


def _build_enricher(cfg, store: JobStore | None) -> Enricher:
    names, lookup = _skills_vocabulary(store)
    llm = _build_llm(cfg)
    if cfg.skills_source == LLM_ONLY:
        if llm is None:
            log.warning("AI is not available: new jobs are saved hidden (pending) until "
                        "`python -m ingest enrich-pending` can read them")
        # The dictionary only gives one name to the same skill; it finds nothing itself.
        return Enricher(None, lookup, llm, cfg.llm_max_calls_per_run, skills_source=LLM_ONLY,
                        llm_max_seconds=cfg.llm_max_minutes * 60)
    from spacy_extractor import SpacySkillExtractor
    return Enricher(SpacySkillExtractor(names), lookup, llm, cfg.llm_max_calls_per_run)


def cmd_run(args) -> int:
    cfg = settings_mod.load()
    store = None if args.dry_run else JobStore.from_settings(cfg)
    enricher = _build_enricher(cfg, store)

    with HttpClient(cfg.user_agent, cfg.http_timeout_s, cfg.http_max_retries, cfg.per_host_interval_s) as http:
        pipeline = Pipeline(
            _sources(cfg, http, args.source, args.company), enricher, store,
            save_batch_size=cfg.save_batch_size,
            max_new_jobs=args.limit if args.limit is not None else cfg.max_new_jobs_per_run,
            dry_run=args.dry_run,
            role_filter=None if (args.all_roles or cfg.role_filter == "all") else tech_role_filter,
            fresh_days=cfg.fresh_days,
            board_max_days=cfg.board_max_days,
            workers=cfg.llm_workers if cfg.skills_source == LLM_ONLY else 1,
        )
        summary = pipeline.run()

    print(json.dumps(summary.to_dict(), indent=2))
    code = exit_code(summary, cfg.max_source_failure_ratio)
    if code:
        log.error("Ingest run failed (exit %d): %d of %d sources failed, aborted=%s",
                  code, summary.units_failed, summary.units, summary.aborted)
    return code


def _raw_from_row(row: dict) -> RawJob:
    from datetime import datetime
    posted = row.get("posted_at")
    return RawJob(
        provider=row["provider"], source_job_id=row.get("source_job_id") or row["job_id"].split(":", 1)[-1],
        title=row.get("job_title") or "", company=row.get("company") or "", url=row.get("apply_url") or "",
        location=row.get("location") or "", department=row.get("department"),
        employment_type=row.get("employment_type"),
        posted_at=datetime.fromisoformat(posted.replace("Z", "+00:00")) if posted else None,
    )


def cmd_enrich_pending(args) -> int:
    """Read jobs saved hidden while the AI was unavailable (budget, time limit,
    quota). Company-board jobs whose text we don't store are read by the next
    daily run instead, when the board lists them again."""
    cfg = settings_mod.load()
    if cfg.skills_source != LLM_ONLY:
        print("INGEST_SKILLS_SOURCE is not 'llm'; nothing to do.")
        return 0
    store = JobStore.from_settings(cfg)
    enricher = _build_enricher(cfg, store)
    if enricher.llm is None:
        print("No AI configured; pending jobs stay hidden.")
        return 0
    since = now_utc() - timedelta(days=cfg.fresh_days)
    rows = store.pending_jobs(args.limit, since, skip_providers=LINK_ONLY_PROVIDERS)
    print(f"{len(rows)} pending job(s) to read")
    done = 0
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max(1, cfg.llm_workers)) as pool:
        jobs = [(_raw_from_row(r), r.get("description") or "") for r in rows]
        results = pool.map(lambda jd: enricher.enrich_markdown(*jd), jobs)
        for (job, _), (_, extraction) in zip(jobs, results):
            if not extraction.pending:
                store.update_enriched(job.job_id, enriched_fields(extraction))
                done += 1
    store.add_discovered_skills(list(enricher.discovered.values()))
    st = enricher.stats
    print(json.dumps({"pending_read": len(rows), "now_shown": done, "still_pending": len(rows) - done,
                      "llm_calls": st.llm_calls, "llm_cache_hits": st.llm_cache_hits,
                      "llm_failed": st.llm_failed, "llm_disabled_reason": st.llm_disabled_reason}, indent=2))
    # A used-up daily quota is expected on the free tier, not a failure.
    return 0


def cmd_check_companies(args) -> int:
    cfg = settings_mod.load()
    companies = load_companies(cfg.companies_file, include_disabled=getattr(args, "all", False))
    if getattr(args, "ats", None):
        companies = [c for c in companies if c.ats == args.ats]
    bad = 0
    with HttpClient(cfg.user_agent, cfg.http_timeout_s, cfg.http_max_retries, cfg.per_host_interval_s) as http:
        source = AtsSource(http, companies, cfg.countries, cfg.user_agent)
        for c in companies:
            r = source.fetch_company(c)
            if r.not_found:
                status = "NOT FOUND (fix the slug or set enabled=false)"
                bad += 1
            elif not r.ok:
                status = f"ERROR {r.error}"
                bad += 1
            else:
                status = f"ok, {len(r.jobs)} jobs in {'/'.join(cfg.countries)}"
            print(f"{c.ats:10} {c.slug:35} {c.name:25} {status}")
    return 1 if bad else 0


def cmd_test_llm(args) -> int:
    import config
    from llm_skill_extractor import LLMSkillExtractor
    model = config.LLM_MODEL
    key = config.api_key_for_model(model)
    print(f"Model:   {model}")
    print(f"API key: {'found (' + str(len(key)) + ' chars)' if key else 'MISSING - set FIREWORKS_API_KEY in .env'}")
    if not key:
        return 1
    ex = LLMSkillExtractor()
    sample = ("## Requirements\n- 4+ years of experience with Python and Django.\n"
              "- Kafka is a plus.\nCTC: 20-30 LPA")
    r = ex.extract(sample, known_skills=["Python"], missing_facts=["experience"], use_cache=False)
    if r.status in ("ok", "partial"):
        print(f"OK: {len(r.skills)} skills, facts={r.facts}")
        return 0
    print(f"FAILED: {ex.fatal_error or ex.last_error or r.warnings}")
    print("Common fixes: check the key at fireworks.ai, check the model id exists "
          "(set LLM_MODEL in .env), and check your Fireworks account has credit.")
    return 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # LiteLLM logs request details at INFO; keep it quiet.
    logging.getLogger("LiteLLM").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(prog="python -m ingest", description="SetuHire job ingest")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Fetch, enrich and store jobs")
    run.add_argument("--source", choices=["all", "ats", "adzuna"], default="all")
    run.add_argument("--company", help="Only this company (slug or name from companies.json)")
    run.add_argument("--limit", type=int, help="Maximum new jobs to store in this run")
    run.add_argument("--dry-run", action="store_true", help="Do not connect to the database or write anything")
    run.add_argument("--all-roles", action="store_true",
                     help="Keep every role, not only tech/product (same as INGEST_ROLE_FILTER=all)")
    run.set_defaults(func=cmd_run)

    check = sub.add_parser("check-companies", help="Verify every board in companies.json")
    check.add_argument("--ats", choices=["greenhouse", "lever", "ashby", "workday"],
                       help="Check only boards on this ATS")
    check.add_argument("--all", action="store_true", help="Also check boards switched off in companies.json")
    check.set_defaults(func=cmd_check_companies)

    pending = sub.add_parser("enrich-pending", help="Let the AI read jobs saved while it was unavailable")
    pending.add_argument("--limit", type=int, default=500, help="Most jobs to read in this run")
    pending.set_defaults(func=cmd_enrich_pending)

    test_llm = sub.add_parser("test-llm", help="Make one LLM call and show the result or the exact error")
    test_llm.set_defaults(func=cmd_test_llm)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
