"""
Workday careers sites (https://<tenant>.<shard>.myworkdayjobs.com/<site>).

Every Workday careers page loads its jobs from a JSON endpoint behind the
page, with no login or key:

    POST https://{host}/wday/cxs/{tenant}/{site}/jobs      list, 20 per page
    GET  https://{host}/wday/cxs/{tenant}/{site}{path}     one job

Workday doesn't document it as a public API, so:
- robots.txt on the careers host is checked first; if it disallows the
  endpoint, or can't be read (anything but a 404), the company is skipped
  and reported, never read.
- Requests use the shared HttpClient: honest user agent, per-host pacing,
  retries with backoff.
- The list is narrowed with the site's own country filter (the "Country"
  facet the careers page shows) when it has one, so a 5,000-job employer
  costs a few pages, not hundreds.
- Only postings whose location mentions India get the detail call.

Each companies.json entry needs: "ats": "workday", "slug": <tenant>,
"host": "<tenant>.<shard>.myworkdayjobs.com", "site": "<site name>".
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from urllib.robotparser import RobotFileParser

from ingest.http import HttpClient, HttpError, NotFound
from ingest.locations import is_in_country
from ingest.models import RawJob
from ingest.sources.base import Company, FetchResult

log = logging.getLogger(__name__)

PAGE_SIZE = 20          # Workday returns nothing (not an error) when asked for more
MAX_PAGES = 150         # 3,000 postings: a safety stop for very large employers
LIST_URL = "https://{host}/wday/cxs/{tenant}/{site}/jobs"
JOB_URL = "https://{host}/wday/cxs/{tenant}/{site}{path}"
PAGE_URL = "https://{host}/en-US/{site}{path}"


def _date(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _location_text(posting: dict) -> str:
    return posting.get("locationsText") or ""


def _detail_locations(info: dict) -> str:
    """Primary + additional locations from a job's detail answer."""
    parts = [info.get("location") or ""]
    parts += [x for x in info.get("additionalLocations") or [] if isinstance(x, str)]
    country = info.get("country")
    if isinstance(country, dict) and country.get("descriptor"):
        parts.append(country["descriptor"])
    return "; ".join(p for p in parts if p)


def country_filter(facets: Any, countries: list[str]) -> dict[str, list[str]]:
    """{"<facetParameter>": [ids]} for the site's country facet values that
    match the countries, or {} when the site has no such facet.

    Facets can be nested (a "Locations" group holding a country facet)."""
    wanted = {c.lower() for c in countries}
    found: dict[str, list[str]] = {}

    def walk(items: Any) -> None:
        for f in items or []:
            if not isinstance(f, dict):
                continue
            param = f.get("facetParameter") or ""
            values = f.get("values") or []
            if "country" in param.lower():
                ids = [v["id"] for v in values
                       if isinstance(v, dict) and v.get("id")
                       and (v.get("descriptor") or "").strip().lower() in wanted]
                if ids:
                    found.setdefault(param, []).extend(ids)
            walk([v for v in values if isinstance(v, dict) and v.get("facetParameter")])

    walk(facets)
    return found


class WorkdayReader:
    def __init__(self, http: HttpClient, countries: list[str], user_agent: str = "*"):
        self.http = http
        self.countries = countries
        self.user_agent = user_agent
        self._robots: dict[str, RobotFileParser | None] = {}

    # -- robots.txt -------------------------------------------------------
    def allowed(self, company: Company) -> bool:
        host = company.host or ""
        if host not in self._robots:
            try:
                text = self.http.get_text(f"https://{host}/robots.txt")
            except Exception as e:  # noqa: BLE001 - unreadable robots.txt: don't read the site
                log.warning("workday/%s: could not read robots.txt (%s); skipping this run", company.slug, e)
                return False  # not cached: the next run tries again
            if text is None:  # no robots.txt: no rules
                self._robots[host] = None
            else:
                rp = RobotFileParser()
                rp.parse(text.splitlines())
                self._robots[host] = rp
        rp = self._robots[host]
        if rp is None:
            return True
        url = LIST_URL.format(host=host, tenant=company.slug, site=company.site)
        return rp.can_fetch(self.user_agent, url)

    # -- fetching ---------------------------------------------------------
    def fetch(self, company: Company) -> FetchResult:
        key = company.slug
        if not self.allowed(company):
            log.warning("workday/%s: skipped (robots.txt disallows the job endpoint or could not be read)", key)
            return FetchResult(provider="workday", key=key,
                               error="robots.txt disallows the job endpoint or could not be read")

        base = {"host": company.host, "tenant": company.slug, "site": company.site}
        postings: list[dict] = []
        total = None
        offset = 0
        complete = False
        facets: dict[str, list[str]] = {}
        try:
            for _ in range(MAX_PAGES):
                page = self.http.post_json(LIST_URL.format(**base),
                                           {"appliedFacets": facets, "limit": PAGE_SIZE, "offset": offset,
                                            "searchText": ""})
                if total is None and not facets:
                    facets = country_filter(page.get("facets"), self.countries)
                    if facets:
                        continue  # start again with only this country's jobs
                if total is None:
                    total = int(page.get("total") or 0)
                batch = page.get("jobPostings") or []
                postings += batch
                offset += PAGE_SIZE
                if not batch or offset >= total:
                    complete = True
                    break
        except NotFound:
            log.warning("workday board %r (%s) not found; check host/site in companies.json", key, company.name)
            return FetchResult(provider="workday", key=key, error="board not found", not_found=True)

        # "2 Locations" hides the cities: those need the detail call to decide.
        candidates = [p for p in postings
                      if is_in_country(_location_text(p), self.countries) or "Locations" in _location_text(p)]
        jobs: list[RawJob] = []
        for p in candidates:
            path = p.get("externalPath")
            if not path:
                continue
            try:
                detail = self.http.get_json(JOB_URL.format(path=path, **base))
            except NotFound:
                continue  # closed between the list and the detail call
            except HttpError as e:
                if e.status != 429:
                    raise
                # Rate-limited part-way: keep what we have, stop asking, and
                # don't close jobs we didn't get to.
                log.warning("workday/%s: rate-limited after %d of %d job pages; keeping those", key,
                            len(jobs), len(candidates))
                complete = False
                break
            info = detail.get("jobPostingInfo") or detail
            location = _detail_locations(info) or _location_text(p)
            if not is_in_country(location, self.countries):
                continue
            jobs.append(RawJob(
                provider="workday",
                source_job_id=f"{key}:{info.get('jobReqId') or path}",
                title=(info.get("title") or p.get("title") or "").strip(),
                company=company.name,
                company_key=key,
                url=info.get("externalUrl") or PAGE_URL.format(path=path, **base),
                location=location,
                description_html=info.get("jobDescription") or "",
                posted_at=_date(info.get("startDate")),
                employment_type=info.get("timeType"),
                raw={"path": path},
            ))
        log.info("workday/%s: %d postings read%s, %d in %s%s", key, len(postings),
                 " (country filter)" if facets else "", len(jobs), "/".join(self.countries),
                 "" if complete else " (stopped early, not closing missing jobs)")
        return FetchResult(provider="workday", key=key, jobs=jobs, complete=complete)
