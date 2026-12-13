"""
Adzuna job search API (licensed aggregator with India coverage).

Sign up at https://developer.adzuna.com to get ADZUNA_APP_ID and ADZUNA_APP_KEY.
Adzuna's terms require showing their attribution and linking jobs back through
`redirect_url`; we store that URL as the job's url. Check the current terms
before going live.

Adzuna returns a short description snippet, not the full posting, so skill and
fact extraction on these jobs is less complete than for ATS jobs. Search results
are not a complete list of a company's jobs, so they are never used to mark
jobs closed (FetchResult.complete stays False); those expire by age instead.
"""
from __future__ import annotations

import logging
from typing import Any, Iterator

from ingest.http import HttpClient, HttpError
from ingest.locations import is_in_country
from ingest.models import RawJob
from ingest.sources.base import FetchResult, parse_iso

log = logging.getLogger(__name__)

ADZUNA_URL = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
RESULTS_PER_PAGE = 50


def parse_adzuna(payload: dict[str, Any], countries: list[str], currency: str = "INR") -> list[RawJob]:
    jobs = []
    for item in payload.get("results") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        location = (item.get("location") or {}).get("display_name") or ""
        area = (item.get("location") or {}).get("area") or []
        if area:
            location = f"{location}; {', '.join(area)}"
        if not is_in_country(location, countries):
            continue
        predicted = str(item.get("salary_is_predicted", "0")) == "1"
        jobs.append(RawJob(
            provider="adzuna",
            source_job_id=str(item["id"]),
            title=(item.get("title") or "").strip(),
            company=((item.get("company") or {}).get("display_name") or "").strip(),
            url=item.get("redirect_url") or "",
            location=location,
            description_html=item.get("description") or "",
            posted_at=parse_iso(item.get("created")),
            employment_type=item.get("contract_time"),
            # Adzuna's category ("Accounting & Finance Jobs", "Teaching Jobs") is the job type.
            department=_category(item),
            # Adzuna estimates salary when the ad has none; only keep stated salaries.
            salary_min=None if predicted else item.get("salary_min"),
            salary_max=None if predicted else item.get("salary_max"),
            salary_currency=None if predicted else currency,
            salary_interval=None if predicted else "year",
            raw={"category": (item.get("category") or {}).get("label")},
        ))
    return jobs


ALL_JOBS = "all"   # query meaning "no keyword": every job in the city


def _category(item: dict[str, Any]) -> str | None:
    label = ((item.get("category") or {}).get("label") or "").strip()
    if not label or label.lower() in ("unknown", "other/general jobs"):
        return None
    return label[:-5] if label.endswith(" Jobs") else label


class AdzunaSource:
    provider = "adzuna"

    def __init__(self, http: HttpClient, app_id: str, app_key: str, country: str,
                 queries: list[str], locations: list[str], countries: list[str],
                 max_days_old: int = 2, max_pages: int = 3):
        self.http = http
        self.app_id = app_id
        self.app_key = app_key
        self.country = country
        self.queries = queries
        self.locations = locations
        self.countries = countries
        self.max_days_old = max_days_old
        self.max_pages = max_pages

    def fetch(self) -> Iterator[FetchResult]:
        for where in self.locations:
            for what in self.queries:
                yield self.fetch_query(what, where)

    def fetch_query(self, what: str, where: str) -> FetchResult:
        key = f"{'all jobs' if what.lower() == ALL_JOBS else what} @ {where}"
        jobs: list[RawJob] = []
        for page in range(1, self.max_pages + 1):
            params = {
                "app_id": self.app_id,
                "app_key": self.app_key,
                "where": where,
                "results_per_page": RESULTS_PER_PAGE,
                "max_days_old": self.max_days_old,
                "sort_by": "date",
            }
            if what.lower() != ALL_JOBS:
                params["what"] = what
            try:
                payload = self.http.get_json(ADZUNA_URL.format(country=self.country, page=page), params=params)
            except HttpError as e:
                # Never log params: they hold the API key.
                log.error("Adzuna query %r page %d failed: HTTP %s", key, page, e.status)
                return FetchResult(provider=self.provider, key=key, jobs=jobs, error=f"HTTP {e.status}")
            batch = parse_adzuna(payload, self.countries)
            jobs.extend(batch)
            if len(payload.get("results") or []) < RESULTS_PER_PAGE:
                break
        log.info("adzuna %r: %d jobs", key, len(jobs))
        return FetchResult(provider=self.provider, key=key, jobs=jobs, complete=False)
