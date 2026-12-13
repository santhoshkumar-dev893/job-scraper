import json

import httpx

from ingest.http import HttpClient
from ingest.sources.ats import AtsSource
from ingest.sources.base import Company

ACME = Company(name="Acme", ats="workday", slug="acme", host="acme.wd5.myworkdayjobs.com", site="AcmeCareers")

POSTINGS = [
    {"title": "Data Engineer", "externalPath": "/job/Bengaluru/Data-Engineer_R1", "locationsText": "Bengaluru, India"},
    {"title": "Nurse", "externalPath": "/job/Chennai/Nurse_R2", "locationsText": "2 Locations"},
    {"title": "Sales Lead", "externalPath": "/job/Austin/Sales_R3", "locationsText": "Austin, TX"},
]
DETAILS = {
    "/job/Bengaluru/Data-Engineer_R1": {"jobPostingInfo": {
        "title": "Data Engineer", "jobReqId": "R1", "location": "Bengaluru, India", "startDate": "2026-12-10",
        "jobDescription": "<p>Python, SQL</p>", "timeType": "Full time",
        "externalUrl": "https://acme.wd5.myworkdayjobs.com/AcmeCareers/job/Bengaluru/Data-Engineer_R1"}},
    "/job/Chennai/Nurse_R2": {"jobPostingInfo": {
        "title": "Nurse", "jobReqId": "R2", "location": "Singapore", "additionalLocations": ["Chennai, Tamil Nadu"],
        "startDate": "2026-12-11", "jobDescription": "<p>Patient care</p>"}},
}


def _client(handler):
    return HttpClient("SetuHireBot/1.0", max_retries=1, per_host_interval_s=0,
                      transport=httpx.MockTransport(handler), sleep=lambda s: None)


def _handler(robots="", calls=None):
    def handler(request):
        if calls is not None:
            calls.append((request.method, request.url.path))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots) if robots is not None else httpx.Response(404)
        if request.method == "POST":
            body = json.loads(request.content)
            page = POSTINGS[body["offset"]:body["offset"] + body["limit"]]
            return httpx.Response(200, json={"total": len(POSTINGS), "jobPostings": page})
        path = request.url.path.split("/AcmeCareers", 1)[1]
        return httpx.Response(200, json=DETAILS[path])
    return handler


def test_reads_india_jobs_including_hidden_multi_location_ones():
    calls = []
    r = AtsSource(_client(_handler(calls=calls)), [], ["India"]).fetch_company(ACME)
    assert r.ok and r.complete
    assert [j.title for j in r.jobs] == ["Data Engineer", "Nurse"]
    de = r.jobs[0]
    assert de.job_id == "workday:acme:R1"
    assert de.url.endswith("/AcmeCareers/job/Bengaluru/Data-Engineer_R1")
    assert de.posted_at.isoformat().startswith("2026-12-10")
    assert "Chennai" in r.jobs[1].location
    # The Austin job never gets a detail call.
    assert ("GET", "/wday/cxs/acme/AcmeCareers/job/Austin/Sales_R3") not in calls
    assert ("POST", "/wday/cxs/acme/AcmeCareers/jobs") in calls


def test_robots_txt_disallow_skips_the_company():
    calls = []
    robots = "User-agent: *\nDisallow: /wday/\n"
    r = AtsSource(_client(_handler(robots=robots, calls=calls)), [], ["India"]).fetch_company(ACME)
    assert not r.ok and "robots.txt" in r.error and not r.complete
    assert all(path == "/robots.txt" for _, path in calls)


def test_missing_robots_txt_means_no_rules():
    r = AtsSource(_client(_handler(robots=None)), [], ["India"]).fetch_company(ACME)
    assert r.ok and len(r.jobs) == 2


def test_unknown_board_is_not_found():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(404)
    r = AtsSource(_client(handler), [], ["India"]).fetch_company(ACME)
    assert r.not_found


def test_workday_entry_needs_host_and_site(tmp_path):
    import pytest

    from ingest.sources import load_companies
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"companies": [{"name": "X", "ats": "workday", "slug": "x"}]}))
    with pytest.raises(ValueError, match="host"):
        load_companies(p)


def test_country_filter_finds_nested_country_facet():
    from ingest.sources.workday import country_filter
    facets = [
        {"facetParameter": "jobFamilyGroup", "values": [{"descriptor": "Engineering", "id": "e1"}]},
        {"facetParameter": "locationMainGroup", "values": [
            {"facetParameter": "locationCountry", "values": [
                {"descriptor": "India", "id": "in1"}, {"descriptor": "United States of America", "id": "us1"}]}]},
    ]
    assert country_filter(facets, ["India"]) == {"locationCountry": ["in1"]}
    assert country_filter([], ["India"]) == {}


def test_uses_country_facet_when_the_site_has_one():
    bodies = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.method == "POST":
            body = json.loads(request.content)
            bodies.append(body)
            if body["appliedFacets"]:
                return httpx.Response(200, json={"total": 1, "jobPostings": POSTINGS[:1]})
            return httpx.Response(200, json={
                "total": 5000, "jobPostings": POSTINGS,
                "facets": [{"facetParameter": "Location_Country", "values": [{"descriptor": "India", "id": "in1"}]}]})
        path = request.url.path.split("/AcmeCareers", 1)[1]
        return httpx.Response(200, json=DETAILS[path])

    r = AtsSource(_client(handler), [], ["India"]).fetch_company(ACME)
    assert r.ok and r.complete
    assert [j.title for j in r.jobs] == ["Data Engineer"]
    assert bodies[-1]["appliedFacets"] == {"Location_Country": ["in1"]}
    assert len(bodies) == 2


def test_unreadable_robots_txt_skips_the_company():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(429)

    r = AtsSource(_client(handler), [], ["India"]).fetch_company(ACME)
    assert not r.ok and "robots.txt" in r.error
    assert set(calls) == {"/robots.txt"}


def test_rate_limit_on_job_pages_keeps_jobs_already_read():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.method == "POST":
            return httpx.Response(200, json={"total": len(POSTINGS), "jobPostings": POSTINGS})
        if "Nurse" in request.url.path:
            return httpx.Response(429)
        path = request.url.path.split("/AcmeCareers", 1)[1]
        return httpx.Response(200, json=DETAILS[path])

    r = AtsSource(_client(handler), [], ["India"]).fetch_company(ACME)
    assert r.ok and not r.complete
    assert [j.title for j in r.jobs] == ["Data Engineer"]
