"""resolver-gateway serve | report | simulate

  resolver-gateway serve --policy infra/gateway/policy.toml          # compose --profile gateway
  resolver-gateway report --policy infra/gateway/policy.toml         # showback + shadow verdict
  resolver-gateway simulate                                          # in-process demo, $0
  resolver-gateway simulate --primary-llm http://localhost:8081/v1 \\
                            --shadow-llm  http://localhost:8082/v1  # real SLM v3 vs v2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")

DEMO_POLICY = Path(__file__).parents[3] / "infra" / "gateway" / "policy.toml"
DEMO_KEYS = {"GW_KEY_OPS_EMEA": "dev-key-ops-emea", "GW_KEY_OPS_APAC": "dev-key-ops-apac",
             "GW_KEY_ANALYTICS": "dev-key-analytics"}


def cmd_serve(args):
    import uvicorn

    from resolver.adapters.blob import get_blob_store
    from resolver.gateway.app import blob_usage_sink, build_gateway
    from resolver.gateway.policy import load_policy

    policy = load_policy(args.policy)
    uvicorn.run(build_gateway(policy, usage_sink=blob_usage_sink(get_blob_store())),
                host=args.host, port=args.port)


def _print_report(store, policy, source: str = "gateway") -> dict:
    from resolver.gateway.report import load_usage, shadow_comparison, showback

    sb = showback(load_usage(store, source), policy.cost_per_1k_tokens_usd,
                  policy.cost_per_call_usd)
    sh = shadow_comparison(store)
    print(sb.to_markdown(index=False) if not sb.empty else "(no gateway usage logged)")
    print("\nshadow vs primary:", json.dumps(sh, indent=2))
    return {"showback": sb, "shadow": sh}


def cmd_report(args):
    import dataclasses

    from resolver.adapters.blob import get_blob_store
    from resolver.gateway.policy import load_policy
    from resolver.gateway.report import load_usage

    store = get_blob_store()
    policy = load_policy(args.policy, env={**DEMO_KEYS, **os.environ})
    if args.measured_cost_usd is not None:
        # M8: replace the placeholder rate with a measured one - what the session cost (Cost
        # Management, ~24 h later) divided by the LLM tokens it served
        usage = load_usage(store, args.source)
        tokens = int(usage["llm_tokens"].fillna(0).sum()) if len(usage) else 0
        rate = args.measured_cost_usd * 1000 / max(1, tokens)
        print(f"measured: ${args.measured_cost_usd} / {tokens:,} tokens = "
              f"${rate:.6f} per 1k tokens (placeholder was ${policy.cost_per_1k_tokens_usd})\n")
        policy = dataclasses.replace(policy, cost_per_1k_tokens_usd=rate)
    _print_report(store, policy, args.source)


class _MeteredRules:
    """Offline stand-in when no llama.cpp is running: the rule extractor, charged the tokens the
    SLM prompt would cost (~4 chars/token + a 40-token answer) so budgets can be exercised.
    Reported as `rules~tokens`; with --primary-llm/--shadow-llm the counts are real."""

    backend = "rules"

    def __init__(self, prompt_chars: int):
        from resolver.extract.rules import RuleExtractor

        self.inner, self.prompt_chars = RuleExtractor(), prompt_chars
        self.model_version = "rules~tokens"

    def extract(self, text: str):
        res = self.inner.extract(text)
        res.tokens = (self.prompt_chars + len(text)) // 4 + 40
        res.model_version = self.model_version
        return res


def _service(store, prefix: str, llm_url: str | None, bundle, model: str):
    from resolver.agent.rag import BM25Retriever
    from resolver.agent.router import TriageService
    from resolver.agent.routes import RouteOptimizer
    from resolver.config import Settings
    from resolver.extract.prompt import build_messages
    from resolver.extract.rules import RuleExtractor

    settings = Settings(inference_log_prefix=prefix, extractor_backend="llm" if llm_url else
                        "rules", llm_base_url=llm_url or "", llm_model=model)
    if llm_url:
        from resolver.extract.llm import LLMExtractor

        extractor, shadow_rules = LLMExtractor(llm_url, model), RuleExtractor()
    else:
        prompt_chars = sum(len(m["content"]) for m in build_messages(""))
        extractor, shadow_rules = _MeteredRules(prompt_chars), None
    svc = TriageService(extractor=extractor, shadow=shadow_rules, breach=bundle,
                        optimizer=RouteOptimizer(), retriever=BM25Retriever(), blob=store,
                        settings=settings)
    return svc, settings


async def _simulate(args, bundle=None) -> dict:
    import httpx

    from resolver.adapters.blob import LocalBlobStore
    from resolver.gateway.app import blob_usage_sink, build_gateway
    from resolver.gateway.policy import load_policy
    from resolver.serving.app import create_app
    from resolver.serving.factory import load_breach_model
    from resolver.sim.cli import load, to_triage_request

    out = Path(args.out)
    store = LocalBlobStore(out / "blob")
    for key in store.list(""):  # fresh run
        (out / "blob" / key).unlink()
    policy = load_policy(args.policy, env={**DEMO_KEYS, **os.environ})
    bundle = bundle or load_breach_model(args.champion)
    prim_svc, prim_set = _service(store, "inference", args.primary_llm, bundle, "extractor")
    shad_svc, shad_set = _service(store, "shadow", args.shadow_llm, bundle, "extractor-shadow")
    clock = {"t": 1_798_000_000.0}  # simulated seconds; one UTC day
    api = create_app(prim_svc, prim_set)
    shadow_api = create_app(shad_svc, shad_set)
    gw = build_gateway(
        policy,
        primary=httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://api"),
        shadow=httpx.AsyncClient(transport=httpx.ASGITransport(app=shadow_api),
                                 base_url="http://shadow"),
        usage_sink=blob_usage_sink(store), clock=lambda: clock["t"], rng=random.Random(0))

    t = load(args.data)
    rows = (t["notices"].merge(t["shipments"], on="shipment_id")
            .sample(n=min(args.n, len(t["notices"])), random_state=0)
            .sort_values("received_at").to_dict("records"))
    keys = {tm.name: tm.key for tm in policy.teams}
    # traffic mix: emea steady, apac bursts past its rate limit, analytics drains its token budget
    plan = []
    for i, row in enumerate(rows):
        team = ("ops-emea", "ops-apac", "analytics")[i % 3]
        plan.append((team, row, 0.1 if 60 <= i < 180 else 2.0))  # a 12-second burst
    plan.insert(5, ("intruder", rows[0], 1.0))

    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=gw), base_url="http://gw")
    for team, row, dt in plan:
        body = to_triage_request(row)
        await client.post("/v1/triage", json=body,
                          headers={"Ocp-Apim-Subscription-Key": keys.get(team, "bogus")})
        await gw.state.drain()  # keep the shadow in step with the simulated clock
        clock["t"] += dt
    await gw.state.drain()

    out.mkdir(parents=True, exist_ok=True)
    rep = _print_report(store, policy)
    (out / "showback.md").write_text(rep["showback"].to_markdown(index=False))
    (out / "shadow.json").write_text(json.dumps(rep["shadow"], indent=2))
    return rep


def cmd_simulate(args):
    asyncio.run(_simulate(args))


def main(argv=None):
    p = argparse.ArgumentParser(prog="resolver-gateway")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--policy", default=os.environ.get("GATEWAY_POLICY", str(DEMO_POLICY)))
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8088)
    s.set_defaults(fn=cmd_serve)
    r = sub.add_parser("report")
    r.add_argument("--policy", default=str(DEMO_POLICY))
    r.add_argument("--source", choices=["gateway", "api"], default="gateway",
                   help="api = the API's own usage log (what exists behind APIM in Azure)")
    r.add_argument("--measured-cost-usd", type=float, default=None,
                   help="session cost from Cost Management -> measured $/1k-token showback rate")
    r.set_defaults(fn=cmd_report)
    m = sub.add_parser("simulate")
    m.add_argument("--policy", default=str(DEMO_POLICY))
    m.add_argument("--data", default="data/raw/drift")
    m.add_argument("--champion", default="artifacts/breach_model/bundle.joblib")
    m.add_argument("--n", type=int, default=450)
    m.add_argument("--primary-llm", default=None)
    m.add_argument("--shadow-llm", default=None)
    m.add_argument("--out", default="reports/gateway_sim")
    m.set_defaults(fn=cmd_simulate)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
