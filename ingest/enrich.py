"""
Turn a RawJob into Markdown plus structured skills, facts and a job profile.

Two modes (INGEST_SKILLS_SOURCE):

"llm" (default since Dec 2026): the AI reads every job. Skills, missing facts
and the job profile (function, domain, seniority, shift, qualifications) all
come from it; a hand check found the AI 96% correct against 68% for the
dictionary. The skills dictionary is used only to give one name to the same
skill ("ReactJS" -> "React"). A job the AI has not read yet (budget, time
limit, quota or error) is marked pending: it is saved hidden and shown once
`python -m ingest enrich-pending` or a later run has read it.

"rules" (old mode, also used when no AI is configured for dry runs). Order of
work, cheapest first:
1. Structured fields from the source (salary, workplace type, location).
2. Rules (ingest.rules): CTC, experience, notice period, work mode, and skill
   levels from the section each skill appears in.
3. spaCy dictionary match for skills.
4. One LLM call, only when the rules leave gaps that matter for scoring:
   no skills found, many skills without a level, or no experience range.
   The call asks only for the facts still missing, and its result is cached by
   description, so a posting is never sent twice.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Protocol

from ingest.locations import cities_in
from ingest.models import Extraction, JobFacts, RawJob, SkillDetail
from ingest.rules import facts_from_rules, level_at, split_lines
from ingest.text import html_to_markdown

log = logging.getLogger(__name__)

UNSPECIFIED = "unspecified"
# Call the LLM when more than this share of found skills have no level.
UNSPECIFIED_SHARE_FOR_LLM = 0.3
# Stop calling the LLM for the rest of the run after this many failures in a row.
MAX_CONSECUTIVE_LLM_FAILURES = 5


class SkillMatcher(Protocol):
    def extract(self, text: str) -> list:  # list of objects with .name, .category, .start
        ...


@dataclass
class EnrichStats:
    llm_calls: int = 0
    llm_cache_hits: int = 0
    llm_skipped_rules_enough: int = 0
    llm_skipped_budget: int = 0
    llm_failed: int = 0
    llm_disabled_reason: str | None = None


# A skill the AI found that isn't in the `skills` dictionary yet is saved
# back there (status "llm_extracted") so the next run's rule matcher knows it, even
# when the AI is off. These limits keep sentences and noise out.
DISCOVER_MIN_CONFIDENCE = 0.7
DISCOVER_MAX_WORDS = 4
DISCOVER_MAX_CHARS = 40


def is_discoverable(name: str, confidence: float | None) -> bool:
    words = name.split()
    return (
        2 <= len(name) <= DISCOVER_MAX_CHARS
        and 1 <= len(words) <= DISCOVER_MAX_WORDS
        and (confidence or 0) >= DISCOVER_MIN_CONFIDENCE
        and any(c.isalpha() for c in name)
        and not name.endswith((".", ":", ";"))
    )


LLM_ONLY = "llm"
RULES = "rules"


class Enricher:
    def __init__(self, spacy: SkillMatcher | None, canonical_lookup: dict[str, tuple[str, str]],
                 llm=None, llm_budget: int = 300, skills_source: str = RULES,
                 llm_max_seconds: float | None = None, clock=time.monotonic):
        self.spacy = spacy
        self.lookup = canonical_lookup
        self.llm = llm
        self.llm_budget = llm_budget
        self.skills_source = skills_source
        self.stats = EnrichStats()
        self._consecutive_failures = 0
        # New skills from the AI this run: lower-case name -> (name, confidence, job_id)
        self.discovered: dict[str, tuple[str, float, str | None]] = {}
        # Several workers call enrich() at once; counters and the budget are shared.
        self._lock = threading.Lock()
        self._reserved = 0
        self._clock = clock
        self._deadline = clock() + llm_max_seconds if llm_max_seconds else None

    @property
    def llm_only(self) -> bool:
        return self.skills_source == LLM_ONLY

    def enrich(self, job: RawJob) -> tuple[str, Extraction]:
        return self.enrich_markdown(job, html_to_markdown(job.description_html))

    def enrich_markdown(self, job: RawJob, description: str) -> tuple[str, Extraction]:
        """Enrich a job whose description is already Markdown (stored jobs re-read later)."""
        if self.llm_only:
            return description, self._enrich_llm_only(job, description)
        job_id = getattr(job, "job_id", None)
        cities = cities_in(job.location) or cities_in(description)
        facts = facts_from_rules(job, description, cities)
        skills = self._rule_skills(description)

        extraction = Extraction(skills=skills, facts=facts, status="rules_only")
        if not description:
            extraction.warnings.append("empty description")
            return description, extraction

        reasons = self._llm_reasons(skills, facts)
        if not reasons:
            self.stats.llm_skipped_rules_enough += 1
            return description, extraction
        if self.llm is None or self.stats.llm_disabled_reason:
            extraction.status = "llm_disabled"
            return description, extraction
        if self.stats.llm_calls >= self.llm_budget:
            self.stats.llm_skipped_budget += 1
            extraction.status = "llm_skipped"
            extraction.warnings.append("llm budget for this run used up")
            return description, extraction

        missing = facts.missing()
        if facts.notice_period_days is None:
            missing.append("notice")
        calls_before = getattr(self.llm, "calls", 0)
        try:
            result = self.llm.extract(description, known_skills=[s.name for s in skills], missing_facts=missing)
        except Exception:  # noqa: BLE001 - enrichment must not kill ingest
            log.exception("LLM extraction raised for %s", job.job_id)
            self._record_failure("exception in extractor")
            extraction.status = "llm_failed"
            return description, extraction

        if getattr(result, "cached", False):
            self.stats.llm_cache_hits += 1
        elif getattr(self.llm, "calls", 0) > calls_before:
            self.stats.llm_calls += 1

        extraction.model = getattr(result, "model", None)
        extraction.warnings.extend(result.warnings)
        if result.status not in ("ok", "partial"):
            self._record_failure(getattr(self.llm, "fatal_error", None) or getattr(self.llm, "last_error", None))
            extraction.status = "llm_failed"
            return description, extraction
        self._consecutive_failures = 0

        extraction.skills = self._merge_llm_skills(skills, result.skills, job_id)
        extraction.facts = self._merge_facts(facts, result.facts)
        extraction.status = "cached" if getattr(result, "cached", False) else f"llm_{result.status}"
        return description, extraction

    def _record_failure(self, reason: str | None) -> None:
        self.stats.llm_failed += 1
        self._consecutive_failures += 1
        fatal = getattr(self.llm, "fatal_error", None)
        if fatal or self._consecutive_failures >= MAX_CONSECUTIVE_LLM_FAILURES:
            self.stats.llm_disabled_reason = reason or "repeated failures"
            log.error("Turning off LLM enrichment for this run after %d failure(s). Last error: %s. "
                      "Jobs are still saved with rule-based results.",
                      self._consecutive_failures, self.stats.llm_disabled_reason)

    # ---- rules ----
    def _rule_skills(self, description: str) -> list[SkillDetail]:
        if not description:
            return []
        lines = split_lines(description)
        out: list[SkillDetail] = []
        for m in self.spacy.extract(description):
            canonical, category = self.lookup.get(m.name.lower(), (m.name, getattr(m, "category", "") or "uncategorized"))
            out.append(SkillDetail(
                name=canonical,
                category=category or "uncategorized",
                requirement=level_at(lines, getattr(m, "start", -1)),
                confidence=1.0,
                sources=["spacy"],
            ))
        return out

    @staticmethod
    def _llm_reasons(skills: list[SkillDetail], facts: JobFacts) -> list[str]:
        reasons = []
        if not skills:
            reasons.append("no skills found")
        else:
            unspecified = sum(1 for s in skills if s.requirement == UNSPECIFIED)
            if unspecified / len(skills) > UNSPECIFIED_SHARE_FOR_LLM:
                reasons.append("skills without level")
        if facts.exp_min_years is None and facts.exp_max_years is None:
            reasons.append("no experience range")
        # Missing CTC alone does not trigger a call: most posts don't state it,
        # and the LLM can't find what isn't there.
        return reasons

    # ---- merging ----
    def _merge_llm_skills(self, rule_skills: list[SkillDetail], llm_skills,
                          job_id: str | None = None) -> list[SkillDetail]:
        merged: dict[str, SkillDetail] = {s.name.lower(): s for s in rule_skills}
        for s in llm_skills:
            raw = s.name.strip()
            canonical, category = self.lookup.get(raw.lower(), (raw, "uncategorized"))
            level = getattr(s.level, "value", s.level)
            if raw.lower() not in self.lookup and is_discoverable(raw, s.confidence):
                self._learn(raw, float(s.confidence), job_id)
            existing = merged.get(canonical.lower())
            if existing is None:
                merged[canonical.lower()] = SkillDetail(
                    name=canonical, category=category, requirement=level,
                    confidence=s.confidence, sources=["llm"], evidence=s.evidence,
                )
            else:
                # A level from the posting's own section headings wins over the LLM's.
                if existing.requirement == UNSPECIFIED and level != UNSPECIFIED:
                    existing.requirement = level
                existing.evidence = existing.evidence or s.evidence
                if "llm" not in existing.sources:
                    existing.sources.append("llm")
        order = {"mandatory": 0, "preferred": 1, "optional": 2, UNSPECIFIED: 3}
        return sorted(merged.values(), key=lambda s: (order.get(s.requirement, 3), s.name.lower()))

    def _learn(self, name: str, confidence: float, job_id: str | None = None) -> None:
        """A new skill from the AI: remember it for the skills table (saved at
        the end of the run) and teach the rule matcher now, so later jobs in
        this same run find it without an AI call."""
        with self._lock:
            self.discovered.setdefault(name.lower(), (name, confidence, job_id))
            self.lookup[name.lower()] = (name, "discovered")
            add = getattr(self.spacy, "add_skill", None) if not self.llm_only else None
            if add is not None:
                add(name)

    @staticmethod
    def _merge_facts(facts: JobFacts, llm_facts) -> JobFacts:
        if llm_facts is None:
            return facts
        for name in ("ctc_min_lpa", "ctc_max_lpa", "exp_min_years", "exp_max_years",
                     "notice_period_days", "work_mode"):
            if getattr(facts, name) is None and getattr(llm_facts, name, None) is not None:
                setattr(facts, name, getattr(llm_facts, name))
        return facts

    # ---- Gemini-only mode ----
    def _llm_unavailable(self) -> str | None:
        if self.llm is None:
            return "no AI configured"
        if self.stats.llm_disabled_reason:
            return f"AI off for this run: {self.stats.llm_disabled_reason}"
        if self._deadline is not None and self._clock() >= self._deadline:
            return "AI time limit for this run reached"
        return None

    def _reserve(self) -> str | None:
        """Take one slot of the run's AI budget, or say why not."""
        with self._lock:
            reason = self._llm_unavailable()
            if reason:
                return reason
            if self.stats.llm_calls + self._reserved >= self.llm_budget:
                self.stats.llm_skipped_budget += 1
                return "AI budget for this run used up"
            self._reserved += 1
            return None

    def _enrich_llm_only(self, job: RawJob, description: str) -> Extraction:
        job_id = getattr(job, "job_id", None)
        cities = cities_in(job.location) or cities_in(description)
        # Source fields and clear patterns (stated salary, "5+ years") are kept;
        # the AI fills what they leave open.
        facts = facts_from_rules(job, description, cities)
        extraction = Extraction(facts=facts, status="llm_pending", pending=True)
        if not description:
            extraction.warnings.append("empty description")
            return extraction

        reason = self._reserve()
        if reason:
            extraction.warnings.append(reason)
            return extraction

        missing = facts.missing()
        if facts.notice_period_days is None:
            missing.append("notice")
        try:
            calls_before = getattr(self.llm, "calls", 0)
            result = self.llm.extract(description, known_skills=[], missing_facts=missing, want_profile=True)
            with self._lock:
                if getattr(result, "cached", False):
                    self.stats.llm_cache_hits += 1
                elif getattr(self.llm, "calls", 0) > calls_before:
                    self.stats.llm_calls += 1
        except Exception:  # noqa: BLE001 - enrichment must not kill ingest
            log.exception("LLM extraction raised for %s", job_id)
            with self._lock:
                self._record_failure("exception in extractor")
            extraction.warnings.append("AI call failed")
            return extraction
        finally:
            with self._lock:
                self._reserved -= 1

        extraction.model = getattr(result, "model", None)
        extraction.warnings.extend(result.warnings)
        if result.status not in ("ok", "partial"):
            with self._lock:
                self._record_failure(getattr(self.llm, "fatal_error", None) or getattr(self.llm, "last_error", None))
            return extraction
        with self._lock:
            self._consecutive_failures = 0

        extraction.skills = self._merge_llm_skills([], result.skills, job_id)
        extraction.facts = self._merge_facts(facts, result.facts)
        profile = getattr(result, "profile", None)
        extraction.profile = profile.model_dump(mode="json") if profile is not None else None
        extraction.status = "cached" if getattr(result, "cached", False) else f"llm_{result.status}"
        extraction.pending = False
        return extraction
