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


def test_llm_turned_off_after_repeated_failures():
    from ingest.enrich import MAX_CONSECUTIVE_LLM_FAILURES
    llm = FakeLLM(status="failed")
    e = make(llm, budget=100)
    for i in range(MAX_CONSECUTIVE_LLM_FAILURES + 5):
        e.enrich(raw_job(i, description_html="<p>Python</p>"))
    assert len(llm.requests) == MAX_CONSECUTIVE_LLM_FAILURES
    assert e.stats.llm_disabled_reason


def test_fatal_error_turns_llm_off_immediately():
    llm = FakeLLM(status="failed")
    llm.fatal_error = "AuthenticationError (HTTP 401)"
    e = make(llm)
    for i in range(3):
        e.enrich(raw_job(i, description_html="<p>Python</p>"))
    assert len(llm.requests) == 1 and "401" in e.stats.llm_disabled_reason


def test_new_ai_skills_are_collected_for_the_dictionary():
    llm = FakeLLM(skills=[
        skill("Python"),                       # already in the dictionary
        skill("Tally ERP"),                    # new: kept
        skill("GST filing", confidence=0.5),   # too unsure: skipped
        skill("Strong communication skills with clients and vendors"),  # a sentence: skipped
    ], facts=facts(exp_min_years=1))
    e = make(llm)
    e.enrich(raw_job(description_html="<p>Python, Tally ERP</p>"))
    assert list(e.discovered) == ["tally erp"]
    name, conf, job_id = e.discovered["tally erp"]
    assert (name, conf, job_id) == ("Tally ERP", 0.9, "greenhouse:1")


def test_a_new_ai_skill_is_matched_by_rules_in_the_next_job_of_the_same_run():
    llm = FakeLLM(skills=[skill("Tally ERP")], facts=facts(exp_min_years=1))
    e = make(llm)
    e.enrich(raw_job(i="1", description_html="<p>Accounts work in Tally ERP</p>"))
    assert llm.calls == 1

    # Second job: the rule matcher now knows Tally ERP, with no AI help.
    e.llm = None
    _, ex = e.enrich(raw_job(i="2", description_html="<h2>Requirements</h2><ul><li>Tally ERP</li></ul><p>2-4 years</p>"))
    assert [s.name for s in ex.skills] == ["Tally ERP"]
    assert ex.skills[0].sources == ["spacy"]
