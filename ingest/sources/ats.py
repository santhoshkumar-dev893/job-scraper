"""
Public job-board APIs of applicant tracking systems.

Greenhouse, Lever and Ashby each publish an open, unauthenticated JSON feed of a
company's open jobs, meant to be embedded in careers pages and read by job
aggregators. Each feed lists every open job for the company, so a job that
disappears from the feed has closed.

Docs:
- Greenhouse: https://developers.greenhouse.io/job-board.html
- Lever:      https://github.com/lever/postings-api
- Ashby:      https://developers.ashbyhq.com/docs/public-job-posting-api
"""
from __future__ import annotations

import logging
from typing import Any, Iterator
from urllib.parse import quote

from ingest.http import HttpClient, HttpError, NotFound
from ingest.locations import is_in_country
from ingest.models import RawJob
from ingest.sources.base import Company, FetchResult, parse_epoch_ms, parse_iso
from ingest.sources.workday import WorkdayReader

log = logging.getLogger(__name__)


def _workplace(value: str | None) -> str | None:
    if not value:
        return None
    v = value.lower().replace("-", "").replace("_", "")
    if "remote" in v:
        return "remote"
    if "hybrid" in v:
        return "hybrid"
    if "onsite" in v or "inoffice" in v or "office" in v:
        return "onsite"
    return None


# --------------------------------------------------------------------------- #
# Greenhouse
# --------------------------------------------------------------------------- #
GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"


def parse_greenhouse(company: Company, payload: dict[str, Any]) -> list[RawJob]:
    jobs = []
    for item in payload.get("jobs") or []:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        location = (item.get("location") or {}).get("name") or ""
        offices = ", ".join(o.get("name", "") for o in item.get("offices") or [] if isinstance(o, dict))
        if offices and offices not in location:
            location = f"{location}; {offices}" if location else offices
        departments = [d.get("name") for d in item.get("departments") or [] if isinstance(d, dict)]
        jobs.append(RawJob(
            provider="greenhouse",
            source_job_id=str(item["id"]),
            title=(item.get("title") or "").strip(),
            company=company.name,
            company_key=company.slug,
            url=item.get("absolute_url") or "",
            location=location,
            description_html=item.get("content") or "",
            posted_at=parse_iso(item.get("first_published") or item.get("updated_at")),
            department=departments[0] if departments else None,
            raw={"id": item.get("id"), "internal_job_id": item.get("internal_job_id")},
        ))
    return jobs


# --------------------------------------------------------------------------- #
# Lever
# --------------------------------------------------------------------------- #
LEVER_URL = "https://api.lever.co/v0/postings/{slug}"


def _lever_description(item: dict[str, Any]) -> str:
    parts = [item.get("description") or item.get("descriptionPlain") or ""]
    for section in item.get("lists") or []:
        if isinstance(section, dict):
            parts.append(f"<h3>{section.get('text', '')}</h3><ul>{section.get('content', '')}</ul>")
    parts.append(item.get("additional") or "")
    return "\n".join(p for p in parts if p)


def parse_lever(company: Company, payload: list[dict[str, Any]]) -> list[RawJob]:
    jobs = []
    for item in payload or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        cats = item.get("categories") or {}
        locations = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
        salary = item.get("salaryRange") or {}
        jobs.append(RawJob(
            provider="lever",
            source_job_id=str(item["id"]),
            title=(item.get("text") or "").strip(),
            company=company.name,
            company_key=company.slug,
            url=item.get("hostedUrl") or item.get("applyUrl") or "",
            location="; ".join(locations),
            description_html=_lever_description(item),
            posted_at=parse_epoch_ms(item.get("createdAt")),
            department=cats.get("team") or cats.get("department"),
            employment_type=cats.get("commitment"),
            workplace_type=_workplace(item.get("workplaceType")),
            salary_min=salary.get("min"),
            salary_max=salary.get("max"),
            salary_currency=salary.get("currency"),
            salary_interval=salary.get("interval"),
            raw={"id": item.get("id")},
        ))
    return jobs


# --------------------------------------------------------------------------- #
# Ashby
# --------------------------------------------------------------------------- #
ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}"


def _ashby_salary(item: dict[str, Any]) -> tuple[float | None, float | None, str | None, str | None]:
    comp = item.get("compensation") or {}
    for tier in comp.get("compensationTiers") or []:
        for c in (tier or {}).get("components") or []:
            if (c or {}).get("compensationType") == "Salary":
                interval = (c.get("interval") or "").lower()
                interval = "year" if "year" in interval else ("month" if "month" in interval else interval or None)
                return c.get("minValue"), c.get("maxValue"), c.get("currencyCode"), interval
    return None, None, None, None


def parse_ashby(company: Company, payload: dict[str, Any]) -> list[RawJob]:
    jobs = []
    for item in payload.get("jobs") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item.get("isListed") is False:
            continue
        locs = [item.get("location") or ""]
        locs += [(s or {}).get("location", "") for s in item.get("secondaryLocations") or []]
        addr = ((item.get("address") or {}).get("postalAddress") or {})
        addr_text = ", ".join(v for v in (addr.get("addressLocality"), addr.get("addressRegion"),
                                          addr.get("addressCountry")) if v)
        if addr_text:
            locs.append(addr_text)
        lo, hi, cur, interval = _ashby_salary(item)
        workplace = _workplace(item.get("workplaceType")) or ("remote" if item.get("isRemote") else None)
        jobs.append(RawJob(
            provider="ashby",
            source_job_id=str(item["id"]),
            title=(item.get("title") or "").strip(),
            company=company.name,
            company_key=company.slug,
            url=item.get("jobUrl") or item.get("applyUrl") or "",
            location="; ".join(l for l in locs if l),
            description_html=item.get("descriptionHtml") or item.get("descriptionPlain") or "",
            posted_at=parse_iso(item.get("publishedAt")),
            department=item.get("department") or item.get("team"),
            employment_type=item.get("employmentType"),
            workplace_type=workplace,
            salary_min=lo, salary_max=hi, salary_currency=cur, salary_interval=interval,
            raw={"id": item.get("id")},
        ))
    return jobs


# --------------------------------------------------------------------------- #
# Source
# --------------------------------------------------------------------------- #
_ENDPOINTS = {
    "greenhouse": (GREENHOUSE_URL, {"content": "true"}, parse_greenhouse),
    "lever": (LEVER_URL, {"mode": "json"}, parse_lever),
    "ashby": (ASHBY_URL, {"includeCompensation": "true"}, parse_ashby),
}


class AtsSource:
    """Reads the public job boards of a list of companies."""

    provider = "ats"

    def __init__(self, http: HttpClient, companies: list[Company], countries: list[str], user_agent: str = "*"):
        self.http = http
        self.companies = companies
        self.countries = countries
        self.workday = WorkdayReader(http, countries, user_agent)

    def fetch(self) -> Iterator[FetchResult]:
        for company in self.companies:
            yield self.fetch_company(company)

    def fetch_company(self, company: Company) -> FetchResult:
        if company.ats == "workday":
            try:
                return self.workday.fetch(company)
            except (HttpError, ValueError, TypeError, AttributeError, KeyError) as e:
                log.error("Failed to read workday board %r: %s", company.slug, e)
                return FetchResult(provider="workday", key=company.slug, error=str(e))
        if company.ats not in _ENDPOINTS:
            return FetchResult(provider=company.ats, key=company.slug, error=f"unknown ats {company.ats!r}")
        url_tpl, params, parser = _ENDPOINTS[company.ats]
        url = url_tpl.format(slug=quote(company.slug, safe=""))
        try:
            payload = self.http.get_json(url, params=params)
            all_jobs = parser(company, payload)
        except NotFound:
            log.warning("%s board %r (%s) not found; check the slug in companies.json",
                        company.ats, company.slug, company.name)
            return FetchResult(provider=company.ats, key=company.slug, error="board not found", not_found=True)
        except (HttpError, ValueError, TypeError, AttributeError, KeyError) as e:
            log.error("Failed to read %s board %r: %s", company.ats, company.slug, e)
            return FetchResult(provider=company.ats, key=company.slug, error=str(e))

        kept = [j for j in all_jobs if is_in_country(j.location, self.countries)]
        log.info("%s/%s: %d open jobs, %d in %s",
                 company.ats, company.slug, len(all_jobs), len(kept), "/".join(self.countries))
        return FetchResult(provider=company.ats, key=company.slug, jobs=kept, complete=True)
