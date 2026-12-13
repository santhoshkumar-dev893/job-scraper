"""
Keep only the roles SetuHire serves: tech, data, product and product design.

The check runs on the title first, then on the department, before any LLM call,
so non-tech postings (sales, marketing, HR, finance, ops) cost nothing.

Rules, in order:
1. A title with a non-tech word ("Sales", "Recruiter", "Accountant", ...) is dropped,
   unless it also has a strong tech word ("Sales Engineer", "Marketing Data Analyst").
2. A title with a tech or product word is kept.
3. Otherwise the department decides (e.g. title "Associate", department "Engineering").
4. Anything else is dropped.
"""
from __future__ import annotations

import re

from ingest.models import RawJob


def _rx(words: list[str]) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(words) + r")\b", re.IGNORECASE)


# Words that make a title tech/product on their own.
_TECH_TITLE = _rx([
    r"engineer(?:s|ing)?", r"developer", r"programmer", r"sde(?:[- ]?(?:i{1,3}|[1-3]))?", r"sdet",
    r"architect", r"dev ?ops", r"devsecops", r"sre", r"site reliability", r"(?:tech|technical) lead",
    r"full[- ]?stack", r"back[- ]?end", r"front[- ]?end", r"mobile", r"android", r"ios",
    r"cloud", r"platform", r"infrastructure", r"database", r"dba", r"data", r"analytics",
    r"machine learning", r"ml", r"ai", r"mlops", r"nlp", r"computer vision", r"deep learning",
    r"scientist", r"qa", r"quality assurance", r"test(?:ing)?", r"automation",
    r"security", r"cyber ?security", r"infosec", r"penetration", r"network",
    r"product manager", r"product owner", r"product lead", r"head of product", r"(?:vp|director),? product",
    r"product management", r"product analyst", r"product designer", r"product design",
    r"ux", r"ui", r"user experience", r"interaction designer", r"technical program manager", r"tpm",
    r"cto", r"software", r"firmware", r"embedded", r"blockchain", r"web3", r"salesforce developer",
    r"sap", r"erp", r"it", r"systems?", r"solutions? architect", r"technology",
])

# Words that make a title clearly non-tech. Beaten only by _STRONG_TECH below.
_NON_TECH_TITLE = _rx([
    r"sales", r"account executive", r"account manager", r"business development", r"bdr", r"sdr",
    r"marketing", r"brand", r"content", r"copywriter", r"communications?", r"public relations", r"pr",
    r"social media", r"seo", r"growth marketer", r"recruit(?:er|ing|ment)", r"talent", r"hr", r"hrbp",
    r"human resources", r"people (?:partner|operations|ops)", r"payroll",
    r"finance", r"financial", r"accountant", r"accounting", r"accounts", r"audit(?:or)?", r"tax",
    r"treasury", r"fp&a", r"controller", r"legal", r"counsel", r"lawyer", r"compliance", r"company secretary",
    r"customer support", r"customer service", r"customer success", r"support executive", r"call cent(?:er|re)",
    r"collections?", r"underwriter", r"credit", r"risk", r"fraud", r"operations executive",
    r"office", r"admin(?:istrative)?", r"receptionist", r"executive assistant", r"facilities",
    r"procurement", r"supply chain", r"logistics", r"warehouse", r"delivery (?:executive|partner)",
    r"data entry", r"field", r"store", r"retail", r"merchandis(?:er|ing)", r"graphic designer", r"communication designer",
    r"visual designer", r"motion designer", r"video", r"photographer", r"illustrator",
    r"teacher", r"tutor", r"faculty", r"nurse", r"doctor", r"pharmacist", r"driver", r"chef",
])

# Tech words strong enough to win over a non-tech word in the same title.
_STRONG_TECH = _rx([
    r"engineer(?:ing)?", r"developer", r"programmer", r"sde", r"sdet", r"architect", r"dev ?ops", r"sre",
    r"data (?:scientist|engineer|analyst)", r"machine learning", r"ml", r"scientist", r"software",
    r"product manager", r"product owner", r"product analyst", r"analytics engineer",
])

_TECH_DEPARTMENT = _rx([
    r"engineering", r"technology", r"tech", r"product", r"data", r"analytics", r"platform",
    r"infrastructure", r"security", r"it", r"research and development", r"r&d", r"r ?& ?d",
    r"machine learning", r"ai", r"design",
])


def is_target_role(title: str, department: str | None = None) -> bool:
    """True for tech, data, product and product-design roles."""
    title = title or ""
    if _NON_TECH_TITLE.search(title):
        return bool(_STRONG_TECH.search(title))
    if _TECH_TITLE.search(title):
        return True
    return bool(department and _TECH_DEPARTMENT.search(department))


def tech_role_filter(job: RawJob) -> bool:
    return is_target_role(job.title, job.department)
