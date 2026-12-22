import json
import math

import httpx

from resolver.data.sft import split_by_time, to_example
from resolver.extract.eval import evaluate
from resolver.extract.llm import LLMExtractor
from resolver.extract.prompt import SYSTEM_PROMPT
from resolver.extract.rules import RuleExtractor
from resolver.taxonomy import Reason


def test_rules_reasonable_on_baseline(baseline_tables):
    m = evaluate(RuleExtractor(), baseline_tables["notices"])["overall"]
    assert 0.75 < m["reason_acc"] < 0.97  # good, but leaves headroom for the SLM
    assert m["delay_within_10pct"] > 0.95


def test_rules_collapse_on_drift(drift_tables):
    m = evaluate(RuleExtractor(), drift_tables["notices"])
    assert m["port_strike"]["unknown_rate"] > 0.9
    assert m["carrier_format_change"]["unknown_rate"] > 0.9
    assert m["baseline"]["unknown_rate"] < 0.25


def test_rules_parses_days_and_ports():
    text = "Port congestion at Rotterdam: berthing delayed by ~2.5 days"
    e = RuleExtractor().extract(text).extraction
    assert e.reason_code is Reason.PORT_CONGESTION
    assert e.port == "NLRTM"
    assert e.est_delay_hours == 60.0


def _mock_llm(content: str, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["response_format"]["type"] == "json_schema"
        assert body["messages"][0]["content"] == SYSTEM_PROMPT
        return httpx.Response(status, json={
            "model": "extractor-v1",
            "usage": {"prompt_tokens": 410, "completion_tokens": 31, "total_tokens": 441},
            "choices": [{"message": {"content": content},
                         "logprobs": {"content": [{"logprob": -0.05}, {"logprob": -0.15}]}}],
        })
    return httpx.Client(base_url="http://llm/v1", transport=httpx.MockTransport(handler))


def test_llm_extractor_parses_json():
    payload = {"reason_code": "LABOR_STRIKE", "port": "nlrtm", "est_delay_hours": 48,
               "hold_code": None}
    r = LLMExtractor("http://llm/v1", client=_mock_llm(json.dumps(payload))).extract("walkout")
    assert r.parse_ok and r.backend == "llm" and r.model_version == "extractor-v1"
    assert r.extraction.reason_code is Reason.LABOR_STRIKE and r.extraction.port == "NLRTM"
    assert 0.85 < r.extraction.confidence < 0.95
    assert r.tokens == 441  # metered per team at the API (M5)


def test_llm_extractor_falls_back_on_garbage():
    r = LLMExtractor("http://llm/v1", client=_mock_llm("not json")).extract(
        "Typhoon warning at SGSIN, held 12 hours")
    assert not r.parse_ok and r.backend == "llm->rules"
    assert r.extraction.reason_code is Reason.WEATHER


def test_llm_extractor_falls_back_on_http_error():
    r = LLMExtractor("http://llm/v1", client=_mock_llm("{}", status=500)).extract("x")
    assert not r.parse_ok


def test_sft_examples_and_time_split(baseline_tables):
    n = baseline_tables["notices"]
    ex = to_example(n.iloc[0].to_dict())
    assert [m["role"] for m in ex["messages"]] == ["system", "user", "assistant"]
    json.loads(ex["messages"][-1]["content"])
    tr, va, te = split_by_time(n)
    assert tr.received_at.max() <= va.received_at.min() <= te.received_at.min()


def _mock_llm_tokens(tokens: list[tuple[str, float]]):
    content = "".join(t for t, _ in tokens)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"model": "extractor-v1", "choices": [{
            "message": {"content": content},
            "logprobs": {"content": [{"token": t, "logprob": lp} for t, lp in tokens]}}]})
    return httpx.Client(base_url="http://llm/v1", transport=httpx.MockTransport(handler))


def test_confidence_scores_only_reason_tokens():
    # punctuation/copied fields are certain (logprob 0); only the reason label is uncertain
    tokens = [('{"reason_code": "', 0.0), ("LAB", -1.0), ("OR_STRIKE", -0.5),
              ('", "port": "NLRTM", "est_delay_hours": 48, "hold_code": null}', 0.0)]
    r = LLMExtractor("http://llm/v1", client=_mock_llm_tokens(tokens)).extract("walkout")
    assert r.parse_ok
    assert abs(r.extraction.confidence - math.exp(-1.5)) < 1e-6  # not diluted to ~0.7
