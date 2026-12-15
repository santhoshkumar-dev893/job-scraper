import threading
import time
from dataclasses import dataclass
from types import SimpleNamespace

from ingest.models import RawJob
from skill_schema import ExtractedFacts, ExtractedSkill


@dataclass
class Match:
    name: str
    category: str
    start: int


class FakeSpacy:
    def __init__(self, vocab):
        self.vocab = vocab

    def add_skill(self, name):
        if name in self.vocab:
            return False
        self.vocab.append(name)
        return True

    def extract(self, text):
        out = []
        for name in self.vocab:
            i = text.find(name)
            if i >= 0:
                out.append(Match(name, "core", i))
        return sorted(out, key=lambda m: m.start)


class FakeLLM:
    def __init__(self, skills=(), facts=None, status="ok", cached=False, profile=None, delay=0.0,
                 leave_out=()):
        self.skills = list(skills)
        self.facts = facts
        self.status = status
        self.cached = cached
        self.profile = profile
        self.delay = delay
        self.calls = 0
        self.requests = []
        self.batches = []          # sizes of extract_many requests
        self.leave_out = set(leave_out)   # descriptions the batch answer "forgets"
        self._lock = threading.Lock()

    def extract(self, description, known_skills=None, missing_facts=None, want_profile=False):
        if self.delay:
            time.sleep(self.delay)
        with self._lock:
            self.requests.append({"known": known_skills, "missing": missing_facts,
                                  "profile": want_profile, "description": description})
            if not self.cached:
                self.calls += 1
        return SimpleNamespace(skills=self.skills, facts=self.facts, status=self.status,
                               warnings=[], model="fake-model", cached=self.cached,
                               profile=self.profile if want_profile else None)

    def extract_many(self, items, want_profile=True, use_cache=True):
        if self.delay:
            time.sleep(self.delay)
        with self._lock:
            self.batches.append(len(items))
            if not self.cached:
                self.calls += 1
        return [None if d in self.leave_out else
                SimpleNamespace(skills=self.skills, facts=self.facts, status=self.status, warnings=[],
                                model="fake-model", cached=self.cached,
                                profile=self.profile if want_profile else None)
                for d, _ in items]


def skill(name, level="mandatory", evidence="x", confidence=0.9):
    return ExtractedSkill(name=name, level=level, evidence=evidence, confidence=confidence)


def facts(**kw):
    return ExtractedFacts(**kw)


def raw_job(i="1", provider="greenhouse", **kw):
    base = dict(provider=provider, source_job_id=str(i), title=f"Engineer {i}", company="Acme",
                company_key="acme", url=f"https://example.com/{i}", location="Bengaluru, India",
                description_html="<h2>Requirements</h2><ul><li>Python</li></ul><p>5+ years of experience</p>")
    base.update(kw)
    return RawJob(**base)


class FakeStore:
    def __init__(self, existing=(), dedup=None, fail_save=False):
        self.rows = {}
        self.existing = set(existing)
        self.dedup = dict(dedup or {})
        self.fail_save = fail_save
        self.saves = []
        self.seen = []
        self.closed = []
        self.runs = []

    def existing_ids(self, ids):
        return {i for i in ids if i in self.existing or i in self.rows}

    def active_by_dedup_key(self, keys):
        return {k: v for k, v in self.dedup.items() if k in keys}

    def save(self, rows):
        from ingest.store import StoreError
        if self.fail_save:
            raise StoreError("db down")
        self.saves.append(len(rows))
        for r in rows:
            self.rows[r["job_id"]] = r

    def mark_seen(self, ids, seen_at):
        self.seen.extend(ids)

    def pending_ids(self, ids):
        return {i for i in ids if (self.rows.get(i) or {}).get("job_state") == "pending_ai"}

    def update_enriched(self, job_id, fields):
        self.updates = getattr(self, "updates", []) + [(job_id, fields)]
        self.rows.setdefault(job_id, {}).update(fields)

    def close_missing(self, provider, key, run_started):
        self.closed.append((provider, key))
        return 0

    def record_run(self, summary):
        self.runs.append(summary)

    def add_discovered_skills(self, skills):
        self.discovered = list(skills)
        return len(skills)
