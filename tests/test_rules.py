import pytest

from ingest.models import RawJob
from ingest.rules import (ctc_from_salary, ctc_from_text, experience_from_text, facts_from_rules,
                          level_at, notice_from_text, split_lines, work_mode_from_text)


@pytest.mark.parametrize("text,expected", [
    ("CTC: ₹25-35 LPA", (25.0, 35.0)),
    ("Salary 25 to 35 lakhs per annum", (25.0, 35.0)),
    ("INR 12,00,000 - 18,00,000 per annum salary", (12.0, 18.0)),
    ("upto 40 LPA", (None, 40.0)),
    ("Budget: 18 LPA", (18.0, 18.0)),
    ("package of 1.2 Cr", (120.0, 120.0)),
    ("We serve 5 lakh users every day", (None, None)),
    ("Team of 30-40 people", (None, None)),
    ("", (None, None)),
])
def test_ctc_from_text(text, expected):
    assert ctc_from_text(text) == expected


def _job(**kw):
    base = dict(provider="lever", source_job_id="1", title="SDE", company="Acme", url="https://x")
    base.update(kw)
    return RawJob(**base)


def test_ctc_from_structured_salary_inr_year_and_month():
    assert ctc_from_salary(_job(salary_min=2_000_000, salary_max=3_000_000, salary_currency="INR",
                                salary_interval="year")) == (20.0, 30.0)
    assert ctc_from_salary(_job(salary_min=150_000, salary_max=200_000, salary_currency="INR",
                                salary_interval="month")) == (18.0, 24.0)


def test_ctc_from_structured_salary_ignores_other_currencies():
    assert ctc_from_salary(_job(salary_min=100_000, salary_max=150_000, salary_currency="USD")) == (None, None)


@pytest.mark.parametrize("text,expected", [
    ("5-8 years of experience", (5.0, 8.0)),
    ("5+ yrs of experience in backend", (5.0, None)),
    ("Minimum 3 years experience", (3.0, None)),
    ("5+ years overall experience; 2+ years of experience with Go", (5.0, None)),
    ("3 years of professional experience", (3.0, None)),
    ("Candidates must be 25 years old", (None, None)),
    ("We have been around for 10 years", (None, None)),
])
def test_experience_from_text(text, expected):
    assert experience_from_text(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("Immediate joiners preferred", 0),
    ("Notice period: 0-30 days", 30),
    ("notice period of 2 months", 60),
    ("Should be able to join within 15 days", 15),
    ("Great team", None),
])
def test_notice_from_text(text, expected):
    assert notice_from_text(text) == expected


def test_work_mode_from_text():
    assert work_mode_from_text("Bengaluru", "This is a hybrid role") == "hybrid"
    assert work_mode_from_text("Remote - India", "") == "remote"
    assert work_mode_from_text("", "This is not a remote role") == "onsite"
    assert work_mode_from_text("", "Remote or hybrid, your choice") is None


def test_skill_levels_from_sections_and_lines():
    md = ("## Requirements\n- Python and Django\n- Kafka is a plus\n"
          "## Nice to have\n- Kubernetes\n"
          "## What you'll do\n- Build APIs in Go\n- Docker is a must\n")
    lines = split_lines(md)
    assert level_at(lines, md.index("Python")) == "mandatory"
    assert level_at(lines, md.index("Kafka")) == "preferred"
    assert level_at(lines, md.index("Kubernetes")) == "preferred"
    assert level_at(lines, md.index("Go")) == "unspecified"
    assert level_at(lines, md.index("Docker")) == "mandatory"


def test_facts_prefer_structured_salary_and_workplace():
    job = _job(salary_min=3_000_000, salary_max=4_000_000, salary_currency="INR", workplace_type="hybrid")
    facts = facts_from_rules(job, "CTC 10-12 LPA. 4-6 years of experience. Remote.", ["Bengaluru"])
    assert (facts.ctc_min_lpa, facts.ctc_max_lpa) == (30.0, 40.0)
    assert (facts.exp_min_years, facts.exp_max_years) == (4.0, 6.0)
    assert facts.work_mode == "hybrid"
    assert facts.city == "Bengaluru"


@pytest.mark.parametrize("text,expected", [
    ("We disbursed 10L loans last year; salary is competitive", (None, None)),
    ("CTC ₹10L - 14L", (10.0, 14.0)),
])
def test_bare_l_needs_rupee_sign(text, expected):
    assert ctc_from_text(text) == expected
