"""Gemini-only mode: the AI reads every job; unread jobs are saved hidden."""
from datetime import datetime, timezone
from urllib.parse import unquote

from postgrest import SyncPostgrestClient

import job_manager
from extraction_cache import MemoryCache
from ingest.enrich import LLM_ONLY, Enricher
from ingest.pipeline import Pipeline
from ingest.sources.base import FetchResult
from ingest.store import PENDING_AI, JobStore, to_row
from llm_skill_extractor import LLMSkillExtractor
from skill_schema import JobProfile, Qualification
from tests.fakes import FakeLLM, FakeStore, facts, raw_job, skill
from tests.test_llm_skill_extractor import DESC, Completion

PROFILE = JobProfile(function="Accounting", domain="Banking", seniority="mid", shift="day",
                     qualifications=[Qualification(name="B.Com", required=True, evidence="B.Com required")])


def make(llm, budget=10, lookup=None, seconds=None, clock=None):
    kw = {"clock": clock} if clock else {}
    return Enricher(None, lookup or {"reactjs": ("React", "frontend")}, llm, budget,
                    skills_source=LLM_ONLY, llm_max_seconds=seconds, **kw)


def test_ai_reads_every_job_and_dictionary_only_renames():
    llm = FakeLLM(skills=[skill("ReactJS"), skill("Tally")], facts=facts(exp_min_years=2), profile=PROFILE)
    # Rules alone would have been "enough" here (skill under Requirements + years); the AI still reads it.
    _, ex = make(llm).enrich(raw_job())
    assert llm.calls == 1 and llm.requests[0]["profile"] is True and llm.requests[0]["known"] == []
    assert sorted(s.name for s in ex.skills) == ["React", "Tally"]
    assert all(s.sources == ["llm"] for s in ex.skills)
    assert ex.profile["function"] == "Accounting" and ex.profile["qualifications"][0]["name"] == "B.Com"
    assert ex.status == "llm_ok" and ex.pending is False
    assert ex.facts.exp_min_years == 5  # stated in the posting; rules keep it


def test_no_ai_means_pending_and_hidden():
    _, ex = make(None).enrich(raw_job())
    assert ex.pending and ex.status == "llm_pending" and ex.skills == []
    row = to_row(raw_job(), "text", ex, datetime.now(timezone.utc))
    assert row["is_active"] is False and row["job_state"] == PENDING_AI


def test_shown_job_row_has_profile_columns():
    llm = FakeLLM(skills=[skill("Tally")], profile=PROFILE)
    _, ex = make(llm).enrich(raw_job())
    row = to_row(raw_job(), "text", ex, datetime.now(timezone.utc))
    assert row["is_active"] is True and row["job_state"] is None
    assert (row["job_function"], row["job_domain"], row["seniority"], row["shift"]) == \
        ("Accounting", "Banking", "mid", "day")
    assert row["qualifications"][0]["required"] is True


def test_budget_and_failures_leave_jobs_pending():
    llm = FakeLLM(skills=[skill("Tally")])
    e = make(llm, budget=1)
    results = [e.enrich(raw_job(i))[1] for i in range(3)]
    assert [r.pending for r in results] == [False, True, True]
    assert e.stats.llm_skipped_budget == 2

    failing = make(FakeLLM(status="failed"))
    assert failing.enrich(raw_job())[1].pending


def test_time_limit_leaves_jobs_pending():
    now = [0.0]
    e = make(FakeLLM(skills=[skill("Tally")]), seconds=60, clock=lambda: now[0])
    assert not e.enrich(raw_job(1))[1].pending
    now[0] = 61
    assert e.enrich(raw_job(2))[1].pending


def test_parallel_workers_keep_order_and_budget():
    llm = FakeLLM(skills=[skill("Tally")], delay=0.01)
    e = make(llm, budget=5)
    store = FakeStore()
    jobs = [raw_job(i) for i in range(12)]
    p = Pipeline([_Src(jobs)], e, store, save_batch_size=4, workers=4)
    s = p.run()
    assert s.jobs_new_saved == 12 and llm.calls == 5
    assert s.jobs_pending_ai == 7 and s.llm_calls == 5
    shown = [r for r in store.rows.values() if r["is_active"]]
    assert len(shown) == 5


def test_pending_jobs_listed_again_are_read_and_shown():
    store = FakeStore()
    store.rows["greenhouse:1"] = {"job_id": "greenhouse:1", "job_state": PENDING_AI, "is_active": False}
    llm = FakeLLM(skills=[skill("Tally")], profile=PROFILE)
    p = Pipeline([_Src([raw_job(1)])], make(llm), store)
    s = p.run()
    assert s.jobs_ai_caught_up == 1 and s.jobs_new_saved == 0
    assert store.rows["greenhouse:1"]["is_active"] is True and store.rows["greenhouse:1"]["job_state"] is None


class _Src:
    def __init__(self, jobs):
        self.jobs = jobs

    def fetch(self):
        yield FetchResult(provider="greenhouse", key="acme", jobs=self.jobs, complete=False)


# ---- extractor ----
def test_extractor_returns_profile_and_drops_ungrounded_qualifications():
    payload = {"skills": [{"name": "Python", "level": "mandatory", "evidence": "Strong Python skills.",
                           "confidence": 0.9}],
               "profile": {"function": "Software engineering", "domain": "SaaS", "seniority": "senior",
                           "shift": "unspecified",
                           "qualifications": [{"name": "B.Tech", "required": True, "evidence": "B.Tech needed"}]}}
    fn = Completion(payload)
    ex = LLMSkillExtractor(model="gemini/test", api_key="k", completion_fn=fn, cache=MemoryCache(),
                           sleep=lambda s: None)
    r = ex.extract(DESC, want_profile=True)
    assert r.profile.function == "Software engineering" and r.profile.seniority == "senior"
    assert r.profile.qualifications == []  # "B.Tech needed" is not in the posting
    assert "PROFILE: yes" in fn.calls[0]["messages"][1]["content"]
    # Cached results keep the profile.
    again = ex.extract(DESC, want_profile=True)
    assert again.cached and again.profile.domain == "SaaS"


def test_profile_and_skills_only_requests_are_cached_separately():
    fn = Completion({"skills": []}, {"skills": []})
    ex = LLMSkillExtractor(model="gemini/test", api_key="k", completion_fn=fn, cache=MemoryCache(),
                           sleep=lambda s: None)
    ex.extract(DESC)
    ex.extract(DESC, want_profile=True)
    assert len(fn.calls) == 2


# ---- queries ----
class _Recorder:
    def __init__(self):
        self._pg = SyncPostgrestClient("http://db.invalid")
        self.params = []

    def table(self, name):
        builder = self._pg.table(name)
        rec = self

        class _T:
            def update(self, values):
                q = builder.update(values)
                q.execute = lambda: (rec.params.append(unquote(str(q.request.params))),
                                     type("R", (), {"data": [{"job_id": "a"}]})())[1]
                return q
        return _T()


def test_mark_seen_never_shows_pending_or_expired_jobs():
    rec = _Recorder()
    JobStore(rec).mark_seen(["a"], datetime.now(timezone.utc))
    assert "or=(job_state.is.null,job_state.not.in.(expired,pending_ai))" in rec.params[0]


def test_close_missing_also_closes_pending_jobs():
    rec = _Recorder()
    JobStore(rec).close_missing("greenhouse", "acme", datetime.now(timezone.utc))
    assert "or=(is_active.eq.true,job_state.eq.pending_ai)" in rec.params[0]


def test_job_manager_expires_pending_jobs_after_fresh_days():
    rec = _Recorder()
    assert job_manager.expire_stale_pending(rec) == 1
    p = rec.params[0]
    assert "job_state=eq.pending_ai" in p and "scraped_at=lt." in p
