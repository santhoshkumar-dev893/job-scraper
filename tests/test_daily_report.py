from collections import Counter
from datetime import datetime, timezone

import daily_report as dr


def _report(**kw):
    r = dr.Report(now=datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc))
    r.run = {"started_at": "2026-12-14T02:21:44+00:00", "finished_at": "2026-12-14T02:41:43+00:00",
             "units": 78, "units_failed": 0, "units_not_found": 0, "jobs_listed": 2768, "jobs_existing": 200,
             "jobs_new_saved": 1796, "jobs_duplicates": 3, "jobs_filtered_stale": 719, "jobs_closed": 4,
             "jobs_new_skipped_cap": 0, "llm_calls": 100, "llm_skipped_budget": 1645, "llm_failed": 0,
             "errors": []}
    r.active, r.new_24h, r.with_skills = 2900, 1796, 2000
    r.by_city = Counter({c: 10 for c in dr.CITIES})
    r.by_provider = Counter({"adzuna": 2800, "lever": 100})
    r.by_type = Counter({"IT": 700, "Accounting & Finance": 170})
    for k, v in kw.items():
        setattr(r, k, v)
    return r


def test_healthy_run_has_no_problems_and_a_clear_subject():
    r = _report()
    r.problems = dr.find_problems(r)
    subject, body = dr.render(r)
    assert r.problems == []
    assert "OK, 1796 new, 2900 live" in subject
    assert "**New jobs saved: 1796**" in body and "took 20 min" in body
    assert "| Chennai | 10 |" in body


def test_problems_are_listed_first():
    r = _report(run=None, by_city=Counter({"Chennai": 5}))
    r.problems = dr.find_problems(r)
    subject, body = dr.render(r)
    assert "No ingest run in the last 30 hours." in r.problems
    assert "No active jobs in Madurai." in r.problems
    assert body.index("Needs attention") < body.index("What users can see now")
    assert "issues" in subject


def test_html_renders_tables_bullets_and_escapes():
    out = dr.to_html("# T\n- **a** <b>\n\n| x | y |\n|---|---|\n| 1 | 2 |\n")
    assert "<h2>T</h2>" in out and "<li><b>a</b> &lt;b&gt;</li>" in out
    assert out.count("<tr>") == 2


def test_no_email_without_settings(monkeypatch):
    for k in ("SMTP_USER", "SMTP_PASSWORD", "REPORT_EMAIL_TO"):
        monkeypatch.delenv(k, raising=False)
    assert dr.send_email("s", "b") is False
