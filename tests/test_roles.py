import pytest

from ingest.pipeline import Pipeline
from ingest.enrich import Enricher
from ingest.roles import is_target_role, tech_role_filter
from ingest.sources.base import FetchResult
from tests.fakes import FakeSpacy, FakeStore, raw_job


@pytest.mark.parametrize("title", [
    "Senior Backend Engineer", "SDE II", "SDE-3", "Engineering Manager", "Lead Database Administrator",
    "Product Manager, Payments", "Senior Product Designer", "Data Scientist", "ML Engineer",
    "DevOps Engineer", "QA Automation Lead", "Site Reliability Engineer", "Full Stack Developer",
    "Android Developer", "Technical Program Manager", "Analytics Engineer", "Security Analyst",
    "Sales Engineer", "Customer Success Engineer", "Marketing Data Analyst",
])
def test_tech_and_product_titles_are_kept(title):
    assert is_target_role(title)


@pytest.mark.parametrize("title", [
    "Communication Designer", "Lead Communication Designer", "Junior Analyst, Risk Management",
    "Account Executive", "Talent Acquisition Partner", "HR Business Partner", "Deputy Manager- FP&A",
    "Chartered Accountant", "Legal Counsel", "Customer Support Executive", "Product Marketing Manager",
    "Business Development Manager", "Data Entry Operator", "Office Administrator", "Graphic Designer",
])
def test_non_tech_titles_are_dropped(title):
    assert not is_target_role(title)


def test_department_decides_vague_titles():
    assert is_target_role("Associate", "Engineering")
    assert is_target_role("Senior Associate", "Product")
    assert not is_target_role("Associate", "Sales")
    assert not is_target_role("Associate", None)
    # A clearly non-tech title is dropped even in a tech department.
    assert not is_target_role("Recruiter", "Engineering")


def test_pipeline_drops_non_tech_roles_before_enrichment():
    jobs = [raw_job(1, title="Backend Engineer"), raw_job(2, title="Account Executive"),
            raw_job(3, title="Associate", department="Engineering")]
    store = FakeStore(existing={"greenhouse:2"})
    enricher = Enricher(FakeSpacy(["Python"]), {"python": ("Python", "core")}, None)
    summary = Pipeline([_Source([FetchResult("greenhouse", "acme", jobs, complete=True)])], enricher, store,
                       role_filter=tech_role_filter).run()
    assert sorted(store.rows) == ["greenhouse:1", "greenhouse:3"]
    assert summary.jobs_filtered_role == 1 and summary.jobs_new_saved == 2
    # The stored non-tech job is not marked seen, so the complete feed soft-closes it.
    assert store.seen == [] and store.closed == [("greenhouse", "acme")]


class _Source:
    provider = "test"

    def __init__(self, results):
        self.results = results

    def fetch(self):
        yield from self.results
