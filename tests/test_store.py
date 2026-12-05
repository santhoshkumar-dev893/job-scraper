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
