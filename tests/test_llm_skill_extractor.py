import json
import re
from types import SimpleNamespace

import litellm

import llm_skill_extractor as mod
from extraction_cache import MemoryCache, cache_key
from llm_skill_extractor import LLMSkillExtractor

DESC = ("## Requirements\n- 5+ years of experience building backend services.\n"
        "- Strong Python skills.\n- Kafka is a plus.\nCTC: 30-40 LPA")


def response(payload):
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


GOOD = {
    "skills": [
        {"name": "Python", "level": "mandatory", "evidence": "Strong Python skills.", "confidence": 0.95},
        {"name": "Kafka", "level": "preferred", "evidence": "Kafka is a plus.", "confidence": 0.9},
    ],
    "facts": {"exp_min_years": 5, "ctc_min_lpa": 30, "ctc_max_lpa": 40,
              "evidence": ["5+ years of experience building backend services.", "CTC: 30-40 LPA"]},
}


class Completion:
    def __init__(self, *items):
        self.items = list(items)
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return response(item)


def make(*items, cache=None):
    fn = Completion(*items)
    return LLMSkillExtractor(model="fireworks_ai/accounts/fireworks/models/test", api_key="k",
                             completion_fn=fn, cache=cache or MemoryCache(), sleep=lambda s: None), fn


def test_timeout_is_in_seconds_not_days():
    ex, fn = make(GOOD)
    ex.extract(DESC)
    assert fn.calls[0]["timeout"] <= 600


def test_uses_json_schema_response_format():
    ex, fn = make(GOOD)
    ex.extract(DESC)
    rf = fn.calls[0]["response_format"]
    assert rf["type"] == "json_schema" and "skills" in rf["json_schema"]["schema"]["properties"]


def test_description_wrapped_with_random_nonce():
    ex, fn = make(GOOD, GOOD)
    ex.extract(DESC, use_cache=False)
    ex.extract(DESC, use_cache=False)
    nonces = [re.search(r"<JOB_DESCRIPTION-([0-9a-f]{16})>", c["messages"][1]["content"]).group(1) for c in fn.calls]
    assert nonces[0] != nonces[1]
    assert fn.calls[0]["messages"][0]["role"] == "system"
    assert DESC.splitlines()[1] not in fn.calls[0]["messages"][0]["content"]


def test_extracts_grounded_skills_and_requested_facts():
    ex, _ = make(GOOD)
    r = ex.extract(DESC, known_skills=["Python"], missing_facts=["experience", "ctc"])
    assert r.status == "ok"
    assert {s.name: s.level.value for s in r.skills} == {"Python": "mandatory", "Kafka": "preferred"}
    assert (r.facts.exp_min_years, r.facts.ctc_min_lpa, r.facts.ctc_max_lpa) == (5, 30, 40)


def test_facts_not_requested_are_ignored():
    ex, _ = make(GOOD)
    r = ex.extract(DESC, missing_facts=["experience"])
    assert r.facts.exp_min_years == 5 and r.facts.ctc_min_lpa is None


def test_facts_without_grounded_evidence_are_dropped():
    bad = {"skills": [], "facts": {"exp_min_years": 9, "evidence": ["made up sentence"]}}
    ex, _ = make(bad)
    r = ex.extract(DESC, missing_facts=["experience"])
    assert r.facts.exp_min_years is None
    assert "facts dropped: no grounded evidence" in r.warnings


def test_ungrounded_skill_dropped_and_status_partial():
    payload = {"skills": [GOOD["skills"][0], {"name": "Rust", "level": "mandatory",
                                               "evidence": "Rust is required.", "confidence": 0.9}]}
    ex, _ = make(payload)
    r = ex.extract(DESC)
    assert [s.name for s in r.skills] == ["Python"] and r.status == "partial" and r.dropped == 1


def test_cache_prevents_second_llm_call():
    cache = MemoryCache()
    ex, fn = make(GOOD, cache=cache)
    first = ex.extract(DESC, known_skills=["Python"])
    again = ex.extract(DESC + "  ", known_skills=["Python"])  # whitespace change: same content
    assert len(fn.calls) == 1 and ex.calls == 1 and ex.cache_hits == 1
    assert again.cached and [s.name for s in again.skills] == [s.name for s in first.skills]


def test_cache_key_depends_on_description_not_just_skills():
    a = cache_key("Job A needs Python", ["Python"], "m", "v")
    b = cache_key("Job B needs Python", ["Python"], "m", "v")
    assert a != b
    assert cache_key("x", ["Python"], "m", "v1") != cache_key("x", ["Python"], "m", "v2")


def test_failed_results_are_not_cached():
    cache = MemoryCache()
    ex, fn = make("not json", "not json", GOOD, cache=cache)
    assert ex.extract(DESC).status == "failed"
    assert ex.extract(DESC).status == "ok"


def test_invalid_json_retried_once_then_succeeds():
    ex, fn = make("{broken", GOOD)
    r = ex.extract(DESC)
    assert r.status == "ok" and len(fn.calls) == 2


def test_retryable_errors_back_off_then_fail():
    err = litellm.RateLimitError("slow down", llm_provider="fireworks_ai", model="m")
    ex, fn = make(err, err, err)
    r = ex.extract(DESC)
    assert r.status == "failed" and len(fn.calls) == mod.MAX_ATTEMPTS


def test_non_retryable_error_stops_immediately():
    ex, fn = make(ValueError("bad request"))
    assert ex.extract(DESC).status == "failed" and len(fn.calls) == 1


def test_empty_description_skips_call():
    ex, fn = make()
    assert ex.extract("   ").status == "skipped" and fn.calls == []


def test_long_description_truncated_with_warning():
    ex, fn = make({"skills": []})
    r = ex.extract("x" * (mod.MAX_DESCRIPTION_CHARS + 50))
    assert "description truncated" in r.warnings


def test_api_key_matches_model_provider(monkeypatch):
    import config
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw")
    monkeypatch.setenv("GEMINI_API_KEY", "gm")
    monkeypatch.setenv("LLM_API_KEY", "generic")
    assert config.api_key_for_model("fireworks_ai/accounts/fireworks/models/x") == "fw"
    assert config.api_key_for_model("accounts/fireworks/models/x") == "fw"
    assert config.api_key_for_model("gemini/gemini-2.5-flash") == "gm"
    assert config.api_key_for_model("mistral/foo") == "generic"


class FakeStatusError(Exception):
    def __init__(self, msg, status):
        super().__init__(msg)
        self.status_code = status


def test_auth_error_is_fatal_and_stops_further_calls():
    ex, fn = make(FakeStatusError("Unauthorized: invalid api key fw_abcdefghijklmnop", 401))
    assert ex.extract(DESC).status == "failed"
    assert ex.fatal_error and "fw_***" in ex.fatal_error and "abcdefghijklmnop" not in ex.fatal_error
    r = ex.extract(DESC + " other job")
    assert r.status == "failed" and len(fn.calls) == 1


def test_schema_rejection_falls_back_to_json_mode():
    ex, fn = make(FakeStatusError("response_format json_schema is not supported for this model", 400), GOOD)
    r = ex.extract(DESC)
    assert r.status == "ok"
    assert fn.calls[0]["response_format"]["type"] == "json_schema"
    assert fn.calls[1]["response_format"] == {"type": "json_object"}


def test_error_message_is_logged_not_just_type(caplog):
    ex, _ = make(FakeStatusError("weird failure", 400))
    ex.extract(DESC)
    assert "weird failure" in caplog.text and "HTTP 400" in caplog.text


def test_gemini_uses_json_mode_no_thinking_and_pacing():
    sleeps = []
    fn = Completion(GOOD, GOOD)
    ex = LLMSkillExtractor(model="gemini/gemini-2.5-flash", api_key="k", completion_fn=fn,
                           cache=MemoryCache(), sleep=sleeps.append)
    ex.min_interval_s = 7
    ex.extract(DESC, use_cache=False)
    ex.extract(DESC, use_cache=False)
    assert fn.calls[0]["response_format"] == {"type": "json_object"}
    assert fn.calls[0]["reasoning_effort"] == "none"
    assert len(sleeps) == 1 and 0 < sleeps[0] <= 7


def test_daily_quota_is_fatal_without_retries():
    err = litellm.RateLimitError("Quota exceeded for metric GenerateRequestsPerDayPerProjectPerModel",
                                 llm_provider="gemini", model="m")
    ex, fn = make(err, GOOD)
    assert ex.extract(DESC).status == "failed"
    assert ex.fatal_error and len(fn.calls) == 1


def test_default_model_is_gemini_and_uses_gemini_key(monkeypatch):
    import config
    monkeypatch.setenv("GEMINI_API_KEY", "gm")
    assert config.api_key_for_model("gemini/gemini-2.5-flash") == "gm"


def test_empty_llm_enabled_env_means_enabled(monkeypatch):
    from ingest.settings import Settings
    monkeypatch.setenv("INGEST_LLM_ENABLED", "")
    assert Settings().llm_enabled
    monkeypatch.setenv("INGEST_LLM_ENABLED", "false")
    assert not Settings().llm_enabled


def test_default_model_is_a_current_gemini_model(monkeypatch):
    import importlib

    import config
    monkeypatch.delenv("LLM_MODEL", raising=False)
    try:
        assert importlib.reload(config).LLM_MODEL == "gemini/gemini-3.5-flash-lite"
        monkeypatch.setenv("LLM_MODEL", "anthropic/claude-haiku-5-5")
        assert importlib.reload(config).LLM_MODEL == "anthropic/claude-haiku-5-5"
    finally:
        monkeypatch.undo()
        importlib.reload(config)
