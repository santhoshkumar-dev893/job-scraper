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


def make(llm, budget=10, lookup=None, seconds=None, clock=None, batch=1):
    kw = {"clock": clock} if clock else {}
    return Enricher(None, lookup or {"reactjs": ("React", "frontend")}, llm, budget,
                    skills_source=LLM_ONLY, llm_max_seconds=seconds, batch_size=batch, **kw)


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


def test_over_budget_is_over_limit_but_errors_stay_pending():
    llm = FakeLLM(skills=[skill("Tally")])
    e = make(llm, budget=1)
    results = [e.enrich(raw_job(i))[1] for i in range(3)]
    assert [r.pending for r in results] == [False, True, True]
    assert [r.over_limit for r in results] == [False, True, True]
    assert e.stats.llm_skipped_budget == 2

    # A failed call is not a daily limit: the job is saved hidden for the hourly catch-up.
    failed = make(FakeLLM(status="failed")).enrich(raw_job())[1]
    assert failed.pending and not failed.over_limit


def test_time_limit_leaves_jobs_pending():
    now = [0.0]
    e = make(FakeLLM(skills=[skill("Tally")]), seconds=60, clock=lambda: now[0])
    assert not e.enrich(raw_job(1))[1].pending
    now[0] = 61
    late = e.enrich(raw_job(2))[1]
    assert late.pending and late.over_limit


def test_parallel_workers_keep_order_and_budget():
    llm = FakeLLM(skills=[skill("Tally")], delay=0.01)
    e = make(llm, budget=5)
    store = FakeStore()
    jobs = [raw_job(i) for i in range(12)]
    p = Pipeline([_Src(jobs)], e, store, save_batch_size=4, workers=4)
    s = p.run()
    # Jobs over the day's AI limit are not saved at all (seen again tomorrow).
    assert s.jobs_new_saved == 5 and llm.calls == 5 and s.llm_calls == 5
    assert s.jobs_skipped_ai_limit == 7 and s.jobs_pending_ai == 0
    assert all(r["is_active"] for r in store.rows.values())
    assert sorted(store.rows) == sorted({r["job_id"] for r in store.rows.values()})


def test_pending_jobs_listed_again_are_read_and_shown():
    store = FakeStore()
    store.rows["greenhouse:1"] = {"job_id": "greenhouse:1", "job_state": PENDING_AI, "is_active": False}
    llm = FakeLLM(skills=[skill("Tally")], profile=PROFILE)
    p = Pipeline([_Src([raw_job(1)])], make(llm), store)
    s = p.run()
    assert s.jobs_ai_caught_up == 1 and s.jobs_new_saved == 0
    assert store.rows["greenhouse:1"]["is_active"] is True and store.rows["greenhouse:1"]["job_state"] is None


def test_failed_ai_call_saves_job_hidden():
    store = FakeStore()
    s = Pipeline([_Src([raw_job(1)])], make(FakeLLM(status="failed")), store).run()
    assert s.jobs_new_saved == 1 and s.jobs_pending_ai == 1
    assert store.rows["greenhouse:1"]["job_state"] == PENDING_AI


# ---- several jobs per AI request ----
def test_five_jobs_per_request_and_budget_counts_requests():
    llm = FakeLLM(skills=[skill("Tally")], profile=PROFILE)
    store = FakeStore()
    jobs = [raw_job(i) for i in range(12)]
    s = Pipeline([_Src(jobs)], make(llm, budget=2, batch=5), store, workers=3).run()
    assert sorted(llm.batches) == [5, 5]          # 2 requests read 10 jobs
    assert s.llm_calls == 2 and s.jobs_new_saved == 10 and s.jobs_skipped_ai_limit == 2
    assert all(r["is_active"] and r["job_function"] == "Accounting" for r in store.rows.values())


def test_job_left_out_of_batch_answer_is_read_alone():
    jobs = [raw_job(i, description_html=f"<p>Accountant job {i}. Tally needed.</p>") for i in range(3)]
    llm = FakeLLM(skills=[skill("Tally")], leave_out={"Accountant job 1. Tally needed."})
    e = make(llm, budget=5, batch=5)
    out = e.enrich_batch(jobs)
    assert [ex.pending for _, ex in out] == [False, False, False]
    assert llm.batches == [3] and len(llm.requests) == 1 and e.stats.llm_calls == 2


def test_batch_sends_trimmed_text_but_saves_full_posting():
    html = ("<h2>Requirements</h2><p>Tally and GST filing.</p>"
            "<h2>Benefits</h2><p>Free lunch and gym.</p>")
    seen = []

    class _LLM(FakeLLM):
        def extract_many(self, items, want_profile=True, use_cache=True):
            seen.extend(d for d, _ in items)
            return super().extract_many(items, want_profile, use_cache)

    jobs = [raw_job(i, description_html=html) for i in range(2)]
    out = make(_LLM(skills=[skill("Tally")]), batch=5).enrich_batch(jobs)
    assert all("Free lunch" not in d and "Tally" in d for d in seen)
    assert "Free lunch" in out[0][0]


def test_search_queries_share_what_is_left_of_the_budget():
    llm = FakeLLM(skills=[skill("Tally")])
    store = FakeStore()
    city1 = [raw_job(f"c{i}", provider="adzuna") for i in range(9)]
    city2 = [raw_job(f"d{i}", provider="adzuna") for i in range(9)]
    src = _Src(city1, provider="adzuna", key="all @ Chennai", more=[city2])
    s = Pipeline([src], make(llm, budget=2, batch=5), store, search_units=2).run()
    # 2 requests x 5 jobs = 10 jobs, split evenly: 5 per city.
    assert sum(1 for k in store.rows if k.startswith("adzuna:c")) == 5
    assert sum(1 for k in store.rows if k.startswith("adzuna:d")) == 5
    assert s.jobs_skipped_ai_limit == 8


class _Src:
    def __init__(self, jobs, provider="greenhouse", key="acme", more=()):
        self.jobs = jobs
        self.provider = provider
        self.key = key
        self.more = list(more)

    def fetch(self):
        yield FetchResult(provider=self.provider, key=self.key, jobs=self.jobs, complete=False)
        for i, jobs in enumerate(self.more):
            yield FetchResult(provider=self.provider, key=f"{self.key}-{i}", jobs=jobs, complete=False)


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


def test_extract_many_sends_one_request_and_checks_each_job_on_its_own_text():
    other = "## Requirements\n- Tally ERP and GST returns.\n- B.Com required."
    payload = {"jobs": [
        {"job": 1, "skills": [{"name": "Python", "level": "mandatory", "evidence": "Strong Python skills.",
                               "confidence": 0.9}]},
        # Evidence from job 1's text does not count for job 2.
        {"job": 2, "skills": [{"name": "Tally", "level": "mandatory", "evidence": "Tally ERP and GST returns.",
                               "confidence": 0.9},
                              {"name": "Kafka", "level": "preferred", "evidence": "Kafka is a plus.",
                               "confidence": 0.9}],
         "profile": {"function": "Accounting", "domain": None, "seniority": "unspecified",
                     "shift": "unspecified",
                     "qualifications": [{"name": "B.Com", "required": True, "evidence": "B.Com required."}]}},
    ]}
    fn = Completion(payload)
    ex = LLMSkillExtractor(model="gemini/test", api_key="k", completion_fn=fn, cache=MemoryCache(),
                           sleep=lambda s: None)
    one, two = ex.extract_many([(DESC, []), (other, [])])
    assert len(fn.calls) == 1 and ex.calls == 1
    prompt = fn.calls[0]["messages"][1]["content"]
    assert "JOB_1" in prompt and "JOB_2" in prompt
    assert [s.name for s in one.skills] == ["Python"]
    assert [s.name for s in two.skills] == ["Tally"]
    assert two.profile.qualifications[0].name == "B.Com"
    # Both answers are cached: asking again sends nothing.
    again = ex.extract_many([(DESC, []), (other, [])])
    assert len(fn.calls) == 1 and all(r.cached for r in again)


def test_extract_many_returns_none_for_jobs_left_out():
    fn = Completion({"jobs": [{"job": 1, "skills": []}]})
    ex = LLMSkillExtractor(model="gemini/test", api_key="k", completion_fn=fn, cache=MemoryCache(),
                           sleep=lambda s: None)
    first, second = ex.extract_many([(DESC, []), ("## About\nAnother job text here.", [])])
    assert first is not None and second is None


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


# ---- trimming before the AI reads a posting ----
def test_trim_drops_benefits_and_legal_but_keeps_the_job():
    from ingest.text import trim_for_ai
    md = ("## About Acme\nAcme builds payment software for Indian banks. "
          + "We have offices in many cities. " * 40
          + "\n## About the role\nYou will file GST returns.\n"
          "## Requirements\n- 3+ years with Tally\n- B.Com\n"
          "## Benefits\n- Free lunch\n- Health insurance\n"
          "## Equal Opportunity\nWe are an equal opportunity employer.\n"
          "**How to apply**\nEmail us your CV.")
    out = trim_for_ai(md)
    assert "payment software for Indian banks." in out        # domain stays
    assert len(out.split("## About the role")[0]) < 450          # long About us is cut
    assert "file GST returns" in out and "3+ years with Tally" in out
    for gone in ("Free lunch", "equal opportunity", "Email us your CV"):
        assert gone not in out
    # Every kept line is word for word from the posting, so quoted evidence still matches.
    assert all(line in md for line in out.splitlines())
