from ingest.enrich import Enricher
from ingest.pipeline import Pipeline, exit_code
from ingest.sources.base import FetchResult
from ingest.text import dedup_key
from tests.fakes import FakeSpacy, FakeStore, raw_job


class ListSource:
    provider = "test"

    def __init__(self, results):
        self.results = results

    def fetch(self):
        yield from self.results


def make(results, store, batch=2, max_new=100):
    enricher = Enricher(FakeSpacy(["Python"]), {"python": ("Python", "core")}, None)
    return Pipeline([ListSource(results)], enricher, store, save_batch_size=batch, max_new_jobs=max_new)


def test_saves_new_in_batches_marks_existing_seen_and_closes_missing():
    store = FakeStore(existing={"greenhouse:1"})
    jobs = [raw_job(i) for i in range(1, 6)]
    summary = make([FetchResult("greenhouse", "acme", jobs, complete=True)], store).run()
    assert store.saves == [2, 2]                         # 4 new jobs, batches of 2
    assert store.seen == ["greenhouse:1"]
    assert store.closed == [("greenhouse", "acme")]
    row = store.rows["greenhouse:2"]
    assert row["skills"] == ["Python"] and row["exp_min_years"] == 5 and row["apply_url"].startswith("https://")
    assert summary.jobs_new_saved == 4 and summary.jobs_existing == 1
    assert exit_code(summary, 0.5) == 0


def test_incomplete_or_failed_feeds_never_close_jobs():
    store = FakeStore()
    make([FetchResult("adzuna", "q", [raw_job(1, provider="adzuna")], complete=False),
          FetchResult("lever", "acme", [], complete=True, error="HTTP 500")], store).run()
    assert store.closed == []


def test_cross_source_duplicates_are_kept_but_linked():
    first = raw_job(1, provider="greenhouse", title="Backend Engineer")
    second = raw_job(7, provider="adzuna", title="Backend Engineer", company="Acme Pvt Ltd")
    store = FakeStore()
    s = make([FetchResult("greenhouse", "acme", [first], complete=True),
              FetchResult("adzuna", "q", [second])], store).run()
    assert store.rows["adzuna:7"]["duplicate_of"] == "greenhouse:1"
    assert "duplicate_of" not in store.rows["greenhouse:1"]
    assert s.jobs_duplicates == 1


def test_duplicate_of_existing_db_job():
    key = dedup_key("Acme", "Engineer 3", "Bengaluru")
    store = FakeStore(dedup={key: "lever:old"})
    make([FetchResult("greenhouse", "acme", [raw_job(3)], complete=True)], store).run()
    assert store.rows["greenhouse:3"]["duplicate_of"] == "lever:old"


def test_database_failure_aborts_and_fails_run():
    store = FakeStore(fail_save=True)
    s = make([FetchResult("greenhouse", "acme", [raw_job(1), raw_job(2)], complete=True)], store).run()
    assert s.aborted and exit_code(s, 0.5) == 2
    assert store.runs  # run summary still recorded


def test_too_many_failed_sources_fails_run_but_bad_slugs_do_not():
    store = FakeStore()
    s = make([FetchResult("lever", "a", error="HTTP 500"), FetchResult("lever", "b", error="HTTP 500"),
              FetchResult("lever", "c", [raw_job(1)], complete=True)], store).run()
    assert exit_code(s, 0.5) == 1
    s2 = make([FetchResult("lever", "a", error="board not found", not_found=True),
               FetchResult("lever", "c", [raw_job(1)], complete=True)], FakeStore()).run()
    assert exit_code(s2, 0.5) == 0


def test_new_job_cap():
    store = FakeStore()
    s = make([FetchResult("greenhouse", "acme", [raw_job(i) for i in range(5)], complete=True)], store, max_new=3).run()
    assert len(store.rows) == 3 and s.jobs_new_skipped_cap == 2


def test_dry_run_writes_nothing():
    s = Pipeline([ListSource([FetchResult("greenhouse", "acme", [raw_job(1)], complete=True)])],
                 Enricher(FakeSpacy([]), {}, None), None).run()
    assert s.jobs_new_saved == 1


def test_titles_are_unescaped():
    store = FakeStore()
    make([FetchResult("lever", "m", [raw_job(1, title="Deputy Manager- FP&amp;A")], complete=True)], store).run()
    assert store.rows["greenhouse:1"]["job_title"] == "Deputy Manager- FP&A"


def test_new_skills_are_saved_at_the_end_of_a_run():
    store = FakeStore()
    p = make([], store)
    p.enricher.discovered = {"tally erp": ("Tally ERP", 0.9, "greenhouse:1")}
    p.run()
    assert store.discovered == [("Tally ERP", 0.9, "greenhouse:1")]


def test_dry_run_saves_no_skills():
    store = FakeStore()
    p = make([], store)
    p.dry_run = True
    p.enricher.discovered = {"tally erp": ("Tally ERP", 0.9, None)}
    p.run()
    assert not hasattr(store, "discovered")


def test_old_postings_are_dropped_and_never_reopened():
    from datetime import datetime, timedelta, timezone

    from ingest.enrich import Enricher
    from ingest.pipeline import Pipeline
    from ingest.sources.base import FetchResult
    from tests.fakes import FakeSpacy, FakeStore, raw_job

    class _Src:
        provider = "test"

        def fetch(self):
            now = datetime.now(timezone.utc)
            yield FetchResult("greenhouse", "acme", [
                raw_job(1, posted_at=now - timedelta(days=2)),
                raw_job(2, posted_at=now - timedelta(days=20)),   # stored before, now stale
                raw_job(3, posted_at=now - timedelta(days=9)),    # new but stale
                raw_job(4),                                       # no date: kept
            ], complete=True)

    store = FakeStore(existing={"greenhouse:2"})
    enricher = Enricher(FakeSpacy(["Python"]), {"python": ("Python", "core")}, None)
    summary = Pipeline([_Src()], enricher, store, fresh_days=7, board_max_days=7).run()
    assert sorted(store.rows) == ["greenhouse:1", "greenhouse:4"]
    assert summary.jobs_filtered_stale == 2
    assert store.seen == []                       # the stale stored job is not reopened
    assert store.closed == [("greenhouse", "acme")]


def test_board_jobs_get_30_days_and_search_results_7():
    from datetime import datetime, timedelta, timezone

    from ingest.enrich import Enricher
    from ingest.pipeline import Pipeline
    from ingest.sources.base import FetchResult
    from tests.fakes import FakeSpacy, FakeStore, raw_job

    now = datetime.now(timezone.utc)

    class _Src:
        provider = "test"

        def fetch(self):
            yield FetchResult("greenhouse", "acme", [raw_job(1, posted_at=now - timedelta(days=12)),
                                                     raw_job(2, posted_at=now - timedelta(days=40))], complete=True)
            yield FetchResult("adzuna", "all jobs @ Chennai", [
                raw_job(3, provider="adzuna", posted_at=now - timedelta(days=12)),
                raw_job(4, provider="adzuna", posted_at=now - timedelta(days=3))], complete=False)

    store = FakeStore()
    enricher = Enricher(FakeSpacy(["Python"]), {"python": ("Python", "core")}, None)
    summary = Pipeline([_Src()], enricher, store, fresh_days=7, board_max_days=30).run()
    assert sorted(store.rows) == ["adzuna:4", "greenhouse:1"]
    assert summary.jobs_filtered_stale == 2
