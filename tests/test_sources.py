import httpx
import pytest

from ingest.http import HttpClient, HttpError, NotFound
from ingest.sources import load_companies
from ingest.sources.adzuna import AdzunaSource, parse_adzuna
from ingest.sources.ats import AtsSource, parse_ashby, parse_greenhouse, parse_lever
from ingest.sources.base import Company

GH = {"jobs": [
    {"id": 101, "title": "Backend Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
     "location": {"name": "Bengaluru, India"}, "content": "&lt;p&gt;Python&lt;/p&gt;",
     "updated_at": "2026-12-01T10:00:00-05:00", "departments": [{"name": "Engineering"}]},
    {"id": 102, "title": "Sales", "absolute_url": "https://x/102", "location": {"name": "New York"}, "content": ""},
]}
LEVER = [
    {"id": "abc", "text": "SDE 2", "hostedUrl": "https://jobs.lever.co/acme/abc", "createdAt": 1764500000000,
     "categories": {"location": "Pune", "team": "Platform", "commitment": "Full-time", "allLocations": ["Pune", "Remote"]},
     "description": "<p>Build things</p>", "lists": [{"text": "Requirements", "content": "<li>Go</li>"}],
     "workplaceType": "hybrid", "salaryRange": {"min": 2500000, "max": 3500000, "currency": "INR", "interval": "per-year-salary"}},
]
ASHBY = {"jobs": [
    {"id": "j1", "title": "ML Engineer", "location": "Remote", "secondaryLocations": [{"location": "Hyderabad"}],
     "isListed": True, "workplaceType": "Remote", "descriptionHtml": "<p>PyTorch</p>",
     "publishedAt": "2026-12-02T00:00:00Z", "jobUrl": "https://jobs.ashbyhq.com/acme/j1",
     "compensation": {"compensationTiers": [{"components": [
         {"compensationType": "Salary", "interval": "1 YEAR", "minValue": 4000000, "maxValue": 5000000, "currencyCode": "INR"}]}]}},
    {"id": "j2", "title": "Hidden", "location": "Bengaluru", "isListed": False, "jobUrl": "https://x"},
]}

ACME = lambda ats: Company(name="Acme", ats=ats, slug="acme")


def test_parse_greenhouse():
    jobs = parse_greenhouse(ACME("greenhouse"), GH)
    assert [j.job_id for j in jobs] == ["greenhouse:101", "greenhouse:102"]
    assert jobs[0].department == "Engineering" and jobs[0].posted_at is not None
    assert jobs[0].company_key == "acme"


def test_parse_lever_keeps_salary_and_sections():
    (job,) = parse_lever(ACME("lever"), LEVER)
    assert job.job_id == "lever:abc"
    assert job.location == "Pune; Remote"
    assert "Requirements" in job.description_html and "Go" in job.description_html
    assert job.workplace_type == "hybrid"
    assert (job.salary_min, job.salary_currency) == (2500000, "INR")


def test_parse_ashby_skips_unlisted_and_reads_compensation():
    jobs = parse_ashby(ACME("ashby"), ASHBY)
    assert [j.source_job_id for j in jobs] == ["j1"]
    assert "Hyderabad" in jobs[0].location
    assert (jobs[0].salary_min, jobs[0].salary_interval) == (4000000, "year")
    assert jobs[0].workplace_type == "remote"


def _client(handler):
    return HttpClient("test-bot", max_retries=2, per_host_interval_s=0,
                      transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_ats_source_filters_to_india_and_marks_complete():
    def handler(request):
        assert request.headers["User-Agent"] == "test-bot"
        assert request.url.params["content"] == "true"
        return httpx.Response(200, json=GH)
    result = AtsSource(_client(handler), [ACME("greenhouse")], ["India"]).fetch_company(ACME("greenhouse"))
    assert result.ok and result.complete
    assert [j.source_job_id for j in result.jobs] == ["101"]


def test_ats_source_reports_bad_slug_as_not_found():
    result = AtsSource(_client(lambda r: httpx.Response(404)), [], ["India"]).fetch_company(ACME("lever"))
    assert result.not_found and not result.ok and not result.complete


def test_ats_source_reports_server_errors():
    result = AtsSource(_client(lambda r: httpx.Response(500)), [], ["India"]).fetch_company(ACME("ashby"))
    assert not result.ok and not result.not_found


def test_http_retries_429_then_succeeds():
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(429, headers={"Retry-After": "1"}) if len(calls) < 2 else httpx.Response(200, json={"ok": 1})
    assert _client(handler).get_json("https://api.example.com/x") == {"ok": 1}
    assert len(calls) == 2


def test_http_gives_up_after_retries():
    with pytest.raises(HttpError):
        _client(lambda r: httpx.Response(503)).get_json("https://api.example.com/x")
    with pytest.raises(NotFound):
        _client(lambda r: httpx.Response(404)).get_json("https://api.example.com/x")


ADZUNA = {"results": [
    {"id": "9", "title": "Data Engineer", "redirect_url": "https://www.adzuna.in/land/ad/9",
     "company": {"display_name": "Foo Pvt Ltd"}, "location": {"display_name": "Bangalore", "area": ["India", "Karnataka"]},
     "description": "Spark, Airflow", "created": "2026-12-03T05:00:00Z",
     "salary_min": 1800000, "salary_max": 2400000, "salary_is_predicted": "0"},
    {"id": "10", "title": "Analyst", "redirect_url": "https://x", "company": {"display_name": "Bar"},
     "location": {"display_name": "Mumbai"}, "salary_min": 900000, "salary_is_predicted": "1"},
]}


def test_parse_adzuna_drops_predicted_salary():
    jobs = parse_adzuna(ADZUNA, ["India"])
    assert [j.job_id for j in jobs] == ["adzuna:9", "adzuna:10"]
    assert jobs[0].salary_currency == "INR" and jobs[1].salary_min is None


def test_adzuna_source_is_never_complete_and_paginates():
    pages = []
    def handler(request):
        pages.append(request.url.path)
        return httpx.Response(200, json=ADZUNA)  # fewer than 50 results: stop after page 1
    src = AdzunaSource(_client(handler), "id", "key", "in", ["data engineer"], ["Bangalore"], ["India"])
    (result,) = list(src.fetch())
    assert result.ok and not result.complete and len(result.jobs) == 2
    assert pages == ["/v1/api/jobs/in/search/1"]


def test_load_companies_skips_disabled(tmp_path):
    p = tmp_path / "c.json"
    p.write_text('{"companies": [{"name": "A", "ats": "lever", "slug": "a"},'
                 ' {"name": "B", "ats": "ashby", "slug": "b", "enabled": false}]}')
    assert [c.slug for c in load_companies(p)] == ["a"]


def test_bundled_companies_file_is_valid():
    from ingest.settings import PACKAGE_DIR
    assert load_companies(PACKAGE_DIR / "companies.json")


def test_bundled_companies_skip_boards_that_were_not_found():
    import json

    from ingest.settings import PACKAGE_DIR
    path = PACKAGE_DIR / "companies.json"
    slugs = {c.slug for c in load_companies(path)}
    assert "postman" not in slugs and "browserstack" not in slugs
    entries = json.loads(path.read_text())["companies"]
    enabled = [e for e in entries if e.get("enabled", True)]
    assert len(slugs) == len(enabled) == 72
    # Every board we still read passed `check-companies`.
    assert all(e["verified"] for e in enabled)


class _FakeAts:
    """Stands in for AtsSource in check-companies: no network."""

    missing: frozenset[str] = frozenset()

    def __init__(self, http, companies, countries, user_agent="*"):
        pass

    def fetch_company(self, company):
        from ingest.sources.base import FetchResult
        r = FetchResult(provider=company.ats, key=company.slug)
        r.not_found = company.slug in self.missing
        return r


class _FakeHttp:
    def __init__(self, *args):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _check_companies(monkeypatch, tmp_path, entries, missing):
    import json
    from types import SimpleNamespace

    import ingest.__main__ as cli
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"companies": entries}))
    cfg = SimpleNamespace(companies_file=path, user_agent="t", http_timeout_s=1, http_max_retries=0,
                          per_host_interval_s=0, countries=["India"])
    monkeypatch.setattr(cli.settings_mod, "load", lambda: cfg)
    monkeypatch.setattr(cli, "HttpClient", _FakeHttp)
    monkeypatch.setattr(cli, "AtsSource", type("Ats", (_FakeAts,), {"missing": frozenset(missing)}))
    return cli.cmd_check_companies(SimpleNamespace())


def test_check_companies_fails_on_a_missing_board(monkeypatch, tmp_path, capsys):
    entries = [{"name": "A", "ats": "lever", "slug": "a"}, {"name": "P", "ats": "greenhouse", "slug": "postman"}]
    assert _check_companies(monkeypatch, tmp_path, entries, {"postman"}) == 1
    assert "NOT FOUND" in capsys.readouterr().out


def test_check_companies_ignores_disabled_boards(monkeypatch, tmp_path, capsys):
    entries = [{"name": "A", "ats": "lever", "slug": "a"},
               {"name": "P", "ats": "greenhouse", "slug": "postman", "enabled": False}]
    assert _check_companies(monkeypatch, tmp_path, entries, {"postman"}) == 0
    out = capsys.readouterr().out
    assert "postman" not in out and "ok" in out


def test_slug_with_space_is_url_encoded():
    seen = []

    def handler(request):
        seen.append(str(request.url).split("?")[0])
        return httpx.Response(200, json=[])
    AtsSource(_client(handler), [], ["India"]).fetch_company(Company(name="Loop AI", ats="lever", slug="Loop AI"))
    assert seen == ["https://api.lever.co/v0/postings/Loop%20AI"]


def test_shipped_company_list_loads():
    from pathlib import Path
    companies = load_companies(Path(__file__).resolve().parent.parent / "ingest" / "companies.json")
    assert len(companies) >= 70
    assert all(c.ats in ("greenhouse", "lever", "ashby", "workday") for c in companies)
    assert len({(c.ats, c.slug.lower()) for c in companies}) == len(companies)


def test_adzuna_all_jobs_query_sends_no_keyword_and_keeps_category():
    seen = []
    payload = {"results": [{"id": "9", "title": "Staff Nurse", "location": {"display_name": "Chennai, Tamil Nadu"},
                            "company": {"display_name": "City Hospital"}, "redirect_url": "https://adzuna/9",
                            "description": "Patient care", "category": {"label": "Healthcare & Nursing Jobs"}}]}

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, json=payload)
    src = AdzunaSource(_client(handler), "id", "key", "in", ["all"], ["Chennai"], ["India"])
    (result,) = list(src.fetch())
    assert "what" not in seen[0] and seen[0]["where"] == "Chennai"
    assert result.key == "all jobs @ Chennai"
    assert result.jobs[0].department == "Healthcare & Nursing"


def test_default_settings_keep_every_job_type(monkeypatch):
    from ingest import settings
    for name in ("INGEST_ROLE_FILTER", "ADZUNA_QUERIES"):
        monkeypatch.delenv(name, raising=False)
    cfg = settings.load()
    assert cfg.role_filter == "all" and cfg.adzuna_queries == ["all"]
