import pytest

from ingest.models import Extraction, JobFacts, SkillDetail
from ingest.store import JobStore, StoreError, to_row
from tests.fakes import raw_job


class Boom:
    def __getattr__(self, name):
        return self

    def __call__(self, *a, **k):
        return self

    def execute(self):
        raise RuntimeError("connection reset")


def test_save_raises_after_retries_instead_of_swallowing():
    store = JobStore(Boom(), sleep=lambda s: None)
    with pytest.raises(StoreError):
        store.save([{"job_id": "x"}])


def test_record_run_never_raises():
    JobStore(Boom(), sleep=lambda s: None).record_run({"units": 1})


def test_to_row_shape():
    ex = Extraction(skills=[SkillDetail("Python", "core", "mandatory", 1.0, ["spacy"])],
                    facts=JobFacts(ctc_min_lpa=20, exp_min_years=4, city="Bengaluru", cities=["Bengaluru"]),
                    status="rules_only")
    from datetime import datetime, timezone
    row = to_row(raw_job(5), "desc", ex, datetime(2026, 12, 4, tzinfo=timezone.utc))
    assert row["job_id"] == "greenhouse:5" and row["source_job_id"] == "5"
    assert row["skills"] == ["Python"]
    assert row["skills_detail"][0]["requirement"] == "mandatory"
    assert row["ctc_min_lpa"] == 20 and row["city"] == "Bengaluru"
    assert row["is_active"] is True and row["last_seen_at"].startswith("2026-12-04")


def test_add_discovered_skills_never_raises():
    assert JobStore(Boom(), sleep=lambda s: None).add_discovered_skills([("Tally", 0.9, None)]) == 0


def test_add_discovered_skills_upserts_pending_rows():
    calls = []

    class Table:
        def upsert(self, rows, **kw):
            calls.append((rows, kw))
            return self

        def execute(self):
            return None

    class Client:
        def table(self, name):
            assert name == "skills"
            return Table()

    n = JobStore(Client(), sleep=lambda s: None).add_discovered_skills([("Tally ERP", 0.876, "adzuna:1")])
    assert n == 1
    rows, kw = calls[0]
    assert rows == [{"skill_name": "Tally ERP", "category": "discovered", "source": "llm",
                     "confidence_score": 88, "validation_status": "llm_extracted",
                     "discovered_from_job_id": "adzuna:1"}]
    assert kw == {"on_conflict": "skill_name", "ignore_duplicates": True}


def test_workday_rows_keep_facts_but_not_the_description_text():
    from dataclasses import replace
    from datetime import datetime, timezone
    ex = Extraction(skills=[SkillDetail("Python", "core", "mandatory", 1.0, ["spacy"])],
                    facts=JobFacts(exp_min_years=4, city="Bengaluru"), status="rules_only")
    job = replace(raw_job(5), provider="workday", company="Acme", url="https://acme.wd5.myworkdayjobs.com/x")
    row = to_row(job, "<p>Long employer text</p>", ex, datetime(2026, 12, 4, tzinfo=timezone.utc))
    assert "Long employer text" not in row["description"]
    assert "Acme" in row["description"]
    assert row["skills"] == ["Python"] and row["exp_min_years"] == 4
    assert row["apply_url"] == "https://acme.wd5.myworkdayjobs.com/x"
    # Change detection still follows the real text.
    assert row["content_hash"] != to_row(job, "other", ex, datetime(2026, 12, 4, tzinfo=timezone.utc))["content_hash"]
