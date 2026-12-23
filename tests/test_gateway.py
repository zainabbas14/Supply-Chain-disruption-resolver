"""M5 gateway: subscription keys, rate limit, call quota, header hygiene, shadow mirroring,
and the API side (gateway secret, per-team token budget)."""

import asyncio
import random

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from resolver.gateway.app import build_gateway
from resolver.gateway.limits import FixedWindow
from resolver.gateway.policy import Policy, Shadow, Team, load_policy

KEYS = {"GW_KEY_OPS_EMEA": "k-emea", "GW_KEY_OPS_APAC": "k-apac", "GW_KEY_ANALYTICS": "k-an"}


def run(coro):
    return asyncio.run(coro)


# --- policy ------------------------------------------------------------------------------------
def test_demo_policy_loads_with_keys_from_env():
    from resolver.gateway.cli import DEMO_POLICY

    p = load_policy(DEMO_POLICY, env={**KEYS, "SHADOW_URL": "http://shadow:8000"})
    assert {t.name for t in p.teams} == {"ops-emea", "ops-apac", "analytics"}
    assert p.team_for_key("k-apac").rate_limit_calls == 20
    assert p.primary_url == "http://api:8000" and p.shadow.url == "http://shadow:8000"
    assert p.team_for_key("") is None and p.team_for_key("nope") is None


def test_policy_refuses_missing_key(tmp_path):
    f = tmp_path / "p.toml"
    f.write_text('[backend]\nprimary="http://x"\n[[team]]\nname="a"\nkey_env="MISSING"\n')
    with pytest.raises(ValueError, match="MISSING"):
        load_policy(f, env={})


# --- limits ------------------------------------------------------------------------------------
def test_fixed_window_rejections_do_not_count_and_window_resets():
    now = {"t": 120.0}
    w = FixedWindow(lambda: now["t"])
    assert [w.hit("a", 2, 60)[0] for _ in range(4)] == [True, True, False, False]
    ok, remaining, retry = w.hit("a", 2, 60)
    assert not ok and remaining == 0 and retry == 60
    now["t"] = 180.0
    assert w.hit("a", 2, 60) == (True, 1, 60)


# --- gateway against an echo backend -------------------------------------------------------------
def _echo(seen: list):
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def echo(path: str, request: Request):
        seen.append({"path": "/" + path, "headers": dict(request.headers),
                     "body": (await request.body()).decode(), "query": str(request.url.query)})
        return JSONResponse({"ok": True}, headers={"x-llm-tokens": "123"})
    return app


def _policy(sample=0.0, **team):
    t = Team(name="ops", key="k1", **({"rate_limit_calls": 3, "quota_calls": 5} | team))
    return Policy(primary_url="http://api", teams=(t,), gateway_secret="s3cret",
                  shadow=Shadow(url="http://shadow", sample=sample))


def _gw(policy, seen, shadow_seen=None, clock=None, sink=None):
    mk = lambda app, url: httpx.AsyncClient(transport=httpx.ASGITransport(app=app),  # noqa: E731
                                            base_url=url)
    gw = build_gateway(policy, primary=mk(_echo(seen), "http://api"),
                       shadow=mk(_echo(shadow_seen), "http://shadow") if shadow_seen is not None
                       else None, usage_sink=sink, clock=clock or (lambda: 1000.0),
                       rng=random.Random(0))
    return gw, mk(gw, "http://gw")


def test_key_required_and_headers_stamped_not_spoofable():
    seen, usage = [], []
    _, c = _gw(_policy(), seen, sink=usage.append)

    async def go():
        assert (await c.post("/v1/triage", json={})).status_code == 401
        r = await c.post("/v1/triage?subscription-key=k1&x=1", json={"a": 1},
                         headers={"x-team": "analytics", "x-team-token-budget": "999999999",
                                  "x-gateway-secret": "forged", "x-shadow": "1"})
        return r
    r = run(go())
    assert r.status_code == 200 and r.headers["x-llm-tokens"] == "123"
    assert r.headers["x-ratelimit-remaining"] == "2" and "x-request-id" in r.headers
    h = seen[0]["headers"]
    assert h["x-team"] == "ops" and h["x-team-token-budget"] == "0"
    assert h["x-gateway-secret"] == "s3cret" and "x-shadow" not in h
    assert "ocp-apim-subscription-key" not in h and seen[0]["query"] == "x=1"
    assert [u["status"] for u in usage] == [401, 200] and usage[1]["llm_tokens"] == 123


def test_rate_limit_429_then_quota_403():
    seen, now = [], {"t": 1000.0}
    _, c = _gw(_policy(), seen, clock=lambda: now["t"])
    hdr = {"Ocp-Apim-Subscription-Key": "k1"}

    async def go():
        codes = [(await c.get("/x", headers=hdr)).status_code for _ in range(4)]
        r429 = await c.get("/x", headers=hdr)
        now["t"] += 60
        codes2 = [(await c.get("/x", headers=hdr)).status_code for _ in range(3)]
        return codes, r429, codes2
    codes, r429, codes2 = run(go())
    assert codes == [200, 200, 200, 429] and int(r429.headers["Retry-After"]) >= 1
    assert codes2 == [200, 200, 403]  # 5 calls/day quota: 3 + 2 used, the 6th is refused
    assert len(seen) == 5


def test_shadow_mirrors_served_posts_with_same_request_id():
    seen, shadow_seen = [], []
    gw, c = _gw(_policy(sample=1.0, rate_limit_calls=50, quota_calls=50), seen, shadow_seen)
    hdr = {"Ocp-Apim-Subscription-Key": "k1", "x-request-id": "req-1"}

    async def go():
        await c.post("/v1/triage", json={"n": 1}, headers=hdr)
        await c.post("/v1/score", json={"n": 2}, headers=hdr)  # not a shadow path
        await c.get("/v1/triage", headers=hdr)  # not a POST
        await gw.state.drain()
    run(go())
    assert len(shadow_seen) == 1 and shadow_seen[0]["body"] == '{"n":1}'
    assert shadow_seen[0]["headers"]["x-shadow"] == "1"
    assert shadow_seen[0]["headers"]["x-request-id"] == "req-1"


def test_shadow_failure_never_reaches_the_client():
    seen = []
    p = _policy(sample=1.0)
    broken = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("down"))), base_url="http://shadow")
    gw = build_gateway(p, primary=httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_echo(seen)), base_url="http://api"), shadow=broken,
        rng=random.Random(0))
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=gw), base_url="http://gw")

    async def go():
        r = await c.post("/v1/triage", json={}, headers={"Ocp-Apim-Subscription-Key": "k1"})
        await gw.state.drain()
        return r
    assert run(go()).status_code == 200 and gw.state.stats["shadow:error"] == 1


# --- API side: gateway secret + token budget -----------------------------------------------------
class _Tokens:
    backend, model_version = "llm", "fake"

    def __init__(self, n):
        from resolver.extract.rules import RuleExtractor

        self.inner, self.n = RuleExtractor(), n

    def extract(self, text):
        r = self.inner.extract(text)
        r.tokens = self.n
        return r


def test_api_requires_gateway_secret_and_enforces_team_token_budget(service, baseline_tables):
    from fastapi.testclient import TestClient

    from resolver.config import Settings
    from resolver.serving.app import create_app
    from tests.conftest import make_request

    service.extractor = _Tokens(400)
    api = create_app(service, Settings(gateway_secret="s3cret"))
    body = make_request(baseline_tables).model_dump(mode="json")
    gw = {"x-gateway-secret": "s3cret", "x-team": "analytics", "x-team-token-budget": "1000"}
    with TestClient(api) as c:
        assert c.get("/health").status_code == 200  # probes stay open
        assert c.post("/v1/triage", json=body).status_code == 401
        assert c.post("/v1/triage", json=body, headers={**gw, "x-gateway-secret": "x"}
                      ).status_code == 401
        rs = [c.post("/v1/triage", json=body, headers=gw) for _ in range(4)]
        assert [r.status_code for r in rs] == [200, 200, 200, 403]  # checked before, charged after
        assert rs[0].headers["x-llm-tokens"] == "400"
        assert rs[1].headers["x-tokens-remaining"] == "200"
        # mirrored shadow copies are platform cost: never charged, never blocked
        assert c.post("/v1/triage", json=body, headers={**gw, "x-shadow": "1"}).status_code == 200
        other = c.post("/v1/triage", json=body, headers={**gw, "x-team": "ops-emea"})
        assert other.status_code == 200  # budgets are per team
    assert api.state.meter.used("analytics") == 1200
    from resolver.gateway.report import load_usage, showback

    sb = showback(load_usage(service.blob, "api")).set_index("team")
    assert sb.loc["analytics", "llm_tokens"] == 1200
    assert sb.loc["analytics", "token_budget_403"] == 1
    assert sb.loc["ops-emea", "llm_tokens"] == 400  # the shadow copy is not in the team's log


def test_simulation_end_to_end(tmp_path, bundle, drift_tables):
    """The offline `resolver-gateway simulate`: every enforcement path fires and every mirrored
    request pairs with a production decision."""
    import argparse

    from resolver.gateway.cli import DEMO_POLICY, _simulate

    data = tmp_path / "drift"
    data.mkdir()
    for name, df in drift_tables.items():
        df.to_parquet(data / f"{name}.parquet")
    args = argparse.Namespace(policy=str(DEMO_POLICY), data=str(data), n=420, primary_llm=None,
                              shadow_llm=None, out=str(tmp_path / "out"), champion=None)
    rep = run(_simulate(args, bundle=bundle))
    sb = rep["showback"].set_index("team")
    assert sb.loc["anonymous", "calls"] == 1 and sb.loc["anonymous", "ok"] == 0
    assert sb.loc["ops-apac", "rate_limited_429"] > 0
    assert sb.loc["analytics", "token_budget_403"] > 0
    assert sb.loc["ops-emea", "ok"] == sb.loc["ops-emea", "calls"]
    assert rep["shadow"]["paired"] == int(sb["mirrored"].sum()) > 0


def test_apim_terraform_matches_local_gateway_policy():
    """infra/terraform/apim.tf renders the same team limits as infra/gateway/policy.toml, so the
    local gateway and APIM enforce the same numbers."""
    import re
    from pathlib import Path

    from resolver.gateway.cli import DEMO_POLICY

    tf = (Path(DEMO_POLICY).parents[1] / "terraform" / "apim.tf").read_text()
    block = tf[tf.index("apim_teams = {"):tf.index("apim_operations")]
    apim = {name: {k: int(v) for k, v in re.findall(r"(\w+)\s*=\s*(\d+)", body)}
            for name, body in re.findall(r'"([\w-]+)"\s*=\s*\{([^}]*)\}', block)}
    local = load_policy(DEMO_POLICY, env=KEYS)
    assert set(apim) == {t.name for t in local.teams}
    for t in local.teams:
        assert apim[t.name] == {"rate_limit_calls": t.rate_limit_calls,
                                "rate_limit_period_s": t.rate_limit_period_s,
                                "quota_calls": t.quota_calls, "token_budget": t.token_budget}
    shadow_pct = re.search(r'variable "shadow_sample_pct".*?default\s*=\s*(\d+)',
                           (Path(DEMO_POLICY).parents[1] / "terraform" / "variables.tf")
                           .read_text(), re.S)
    assert int(shadow_pct.group(1)) == round(local.shadow.sample * 100)


def test_shadow_comparison_excludes_and_flags_slm_fallbacks(tmp_path):
    """Live demo bug: the shadow's SLM timed out and it fell back to rules, so the report compared
    v3 with the rule extractor and called it 85% agreement. Fallback rows are now excluded and a
    fallback rate above 5% marks the comparison invalid."""
    import json

    from resolver.adapters.blob import LocalBlobStore
    from resolver.gateway.report import shadow_comparison

    store = LocalBlobStore(tmp_path)

    def rec(nid, reason, backend, model):
        return json.dumps({"notice_id": nid, "ts": "2026-12-23T00:00:00", "risk_tier": "low",
                           "route": "auto", "latency_ms": 10.0,
                           "extraction": {"backend": backend, "model_version": model,
                                          "extraction": {"reason_code": reason}}})

    for i in range(20):
        store.append_line("inference/dt=2026-12-23/a.jsonl", rec(f"n{i}", "ROLLOVER", "llm", "v3"))
        if i < 4:  # shadow fell back to rules and could not read the notice
            store.append_line("shadow/dt=2026-12-23/a.jsonl", rec(f"n{i}", "UNKNOWN", "rules",
                                                                  "rules-1.0"))
        else:
            reason = "PORT_CONGESTION" if i < 6 else "ROLLOVER"
            store.append_line("shadow/dt=2026-12-23/a.jsonl", rec(f"n{i}", reason, "llm", "v2"))
    r = shadow_comparison(store)
    assert r["paired"] == 20 and r["compared"] == 16
    assert r["llm_fallback_rate"] == {"primary": 0.0, "shadow": 0.2} and r["valid"] is False
    assert r["reason_agreement"] == 0.875 and r["shadow_model"] == "v2"
    assert r["top_disagreements"] == ["ROLLOVER -> PORT_CONGESTION: 2"]
