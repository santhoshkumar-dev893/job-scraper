from ingest.enrich import Enricher
from tests.fakes import FakeLLM, FakeSpacy, facts, raw_job, skill


def make(llm=None, vocab=("Python", "Kafka"), budget=10):
    lookup = {v.lower(): (v, "core") for v in vocab}
    return Enricher(FakeSpacy(list(vocab)), lookup, llm, budget)


def test_rules_alone_when_enough():
    llm = FakeLLM()
    e = make(llm)
    md, ex = e.enrich(raw_job())
    assert "## Requirements" in md
    assert [(s.name, s.requirement) for s in ex.skills] == [("Python", "mandatory")]
    assert ex.facts.exp_min_years == 5 and ex.facts.city == "Bengaluru"
    assert ex.status == "rules_only"
    assert llm.calls == 0 and e.stats.llm_skipped_rules_enough == 1


def test_llm_called_when_experience_missing_and_fills_only_gaps():
    llm = FakeLLM(skills=[skill("Python", "preferred"), skill("Kafka", "preferred")],
                  facts=facts(exp_min_years=3, exp_max_years=6))
    e = make(llm)
    job = raw_job(description_html="<h2>Requirements</h2><ul><li>Python</li></ul><p>Kafka would be nice</p>")
    _, ex = e.enrich(job)
    assert llm.calls == 1
    assert "experience" in llm.requests[0]["missing"] and "ctc" in llm.requests[0]["missing"]
    levels = {s.name: s.requirement for s in ex.skills}
    # The section heading said Requirements: the rule level wins over the LLM's.
    assert levels == {"Python": "mandatory", "Kafka": "preferred"}
    assert (ex.facts.exp_min_years, ex.facts.exp_max_years) == (3, 6)
    assert ex.status == "llm_ok"


def test_llm_failure_keeps_rule_results():
    llm = FakeLLM(status="failed")
    _, ex = make(llm).enrich(raw_job(description_html="<p>Python</p>"))
    assert ex.status == "llm_failed" and [s.name for s in ex.skills] == ["Python"]


def test_budget_stops_llm_calls():
    llm = FakeLLM()
    e = make(llm, budget=1)
    for i in range(3):
        e.enrich(raw_job(i, description_html="<p>Python</p>"))
    assert llm.calls == 1 and e.stats.llm_skipped_budget == 2


def test_cache_hits_do_not_count_against_budget():
    llm = FakeLLM(cached=True)
    e = make(llm, budget=1)
    for i in range(3):
        _, ex = e.enrich(raw_job(i, description_html="<p>Python</p>"))
    assert e.stats.llm_cache_hits == 3 and e.stats.llm_skipped_budget == 0
    assert ex.status == "cached"


def test_no_llm_configured():
    _, ex = make(None).enrich(raw_job(description_html="<p>Python</p>"))
    assert ex.status == "llm_disabled"
