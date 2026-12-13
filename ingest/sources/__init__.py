"""Job sources. Every source here uses a public or licensed API; none scrape sites whose terms forbid it."""
from __future__ import annotations

import json
from pathlib import Path

from ingest.sources.base import Company, FetchResult, Source

ATS_PROVIDERS = ("greenhouse", "lever", "ashby", "workday")


def load_companies(path: Path, include_disabled: bool = False) -> list[Company]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    companies = []
    for entry in data.get("companies", []):
        disabled = entry.get("enabled", True) is False
        if disabled and (not include_disabled or entry.get("ats") not in ATS_PROVIDERS):
            continue  # a switched-off entry may name an ATS we can't read yet
        if entry.get("ats") not in ATS_PROVIDERS:
            raise ValueError(f"companies.json: unknown ats {entry.get('ats')!r} for {entry.get('name')!r}")
        if entry["ats"] == "workday" and not (entry.get("host") and entry.get("site")):
            raise ValueError(f"companies.json: workday entry {entry.get('name')!r} needs 'host' and 'site'")
        companies.append(Company(name=entry["name"], ats=entry["ats"], slug=entry["slug"], note=entry.get("note"),
                                 host=entry.get("host"), site=entry.get("site")))
    return companies


__all__ = ["Company", "FetchResult", "Source", "load_companies", "ATS_PROVIDERS"]
