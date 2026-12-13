"""Recognise Indian locations in free-text location strings and normalise city names."""
from __future__ import annotations

import re

# Canonical city -> spellings seen in job feeds.
CITY_ALIASES: dict[str, list[str]] = {
    "Bengaluru": ["bengaluru", "bangalore", "blr"],
    "Mumbai": ["mumbai", "bombay", "navi mumbai", "thane"],
    "Delhi NCR": ["delhi", "new delhi", "ncr", "delhi ncr"],
    "Gurugram": ["gurugram", "gurgaon"],
    "Noida": ["noida", "greater noida"],
    "Hyderabad": ["hyderabad", "secunderabad"],
    "Chennai": ["chennai", "madras"],
    "Pune": ["pune"],
    "Kolkata": ["kolkata", "calcutta"],
    "Ahmedabad": ["ahmedabad"],
    "Kochi": ["kochi", "cochin", "ernakulam", "kakkanad", "infopark"],
    "Thiruvananthapuram": ["thiruvananthapuram", "trivandrum"],
    "Jaipur": ["jaipur"],
    "Chandigarh": ["chandigarh", "mohali"],
    "Coimbatore": ["coimbatore", "kovai"],
    "Madurai": ["madurai"],
    "Indore": ["indore"],
    "Mysuru": ["mysuru", "mysore"],
}

_STATES = [
    "karnataka", "maharashtra", "telangana", "tamil nadu", "haryana", "uttar pradesh",
    "west bengal", "gujarat", "kerala", "rajasthan", "andhra pradesh", "punjab", "goa",
]

_ALIAS_TO_CITY = {alias: city for city, aliases in CITY_ALIASES.items() for alias in aliases}
_ALIAS_RE = re.compile(
    r"\b(" + "|".join(sorted((re.escape(a) for a in _ALIAS_TO_CITY), key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_INDIA_RE = re.compile(r"\bindia\b", re.IGNORECASE)
# The bare code "IN" is not used: US feeds use it for Indiana ("Indianapolis, IN").
_STATE_RE = re.compile(r"\b(" + "|".join(_STATES) + r")\b", re.IGNORECASE)


def cities_in(text: str | None) -> list[str]:
    """Canonical Indian cities mentioned in text, in order, without repeats."""
    if not text:
        return []
    out: list[str] = []
    for m in _ALIAS_RE.finditer(text):
        city = _ALIAS_TO_CITY[m.group(1).lower()]
        if city not in out:
            out.append(city)
    return out


def is_in_country(location: str | None, countries: list[str]) -> bool:
    """True when the location string points at one of the countries.

    Only India has city-level matching; other countries match by name.
    """
    if not location:
        return False
    for country in countries:
        if country.lower() == "india":
            if _INDIA_RE.search(location) or cities_in(location) or _STATE_RE.search(location):
                return True
        elif re.search(rf"\b{re.escape(country)}\b", location, re.IGNORECASE):
            return True
    return False


def primary_city(location: str | None) -> str | None:
    found = cities_in(location)
    return found[0] if found else None
