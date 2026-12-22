"""Local API gateway: the APIM stand-in (M5). Same image as the API, `resolver-gateway serve`.

Per request, in APIM's order:
  1. subscription key (Ocp-Apim-Subscription-Key header or subscription-key query) -> team; 401
  2. rate limit per subscription (fixed window) -> 429 + Retry-After
  3. daily call quota per subscription -> 403
  4. forward to the primary API with x-team, x-team-token-budget, x-request-id and the gateway
     secret; client-supplied copies of those headers are dropped (no spoofing a team or budget)
  5. mirror a sample of the POSTs production served (2xx) on the shadow paths to the shadow
     revision, fire-and-forget: the client never waits on, or sees, the shadow
     (APIM: <send-one-way-request> in the outbound section)
  6. log one usage record per request (team, status, tokens from x-llm-tokens, latency, mirrored)
     -> per-team showback (gateway/report.py)
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from resolver.gateway.limits import FixedWindow
from resolver.gateway.policy import Policy

log = logging.getLogger("resolver.gateway")

KEY_HEADER = "ocp-apim-subscription-key"
_STRIP = {"host", "content-length", "connection", "keep-alive", "transfer-encoding", KEY_HEADER,
          "x-team", "x-team-token-budget", "x-gateway-secret", "x-shadow"}
_PASS_BACK = ("content-type", "x-llm-tokens", "x-tokens-remaining")
DAY_S = 86_400


def _error(status: int, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"statusCode": status, "message": message}, status, headers=headers)


def build_gateway(policy: Policy, primary: httpx.AsyncClient | None = None,
                  shadow: httpx.AsyncClient | None = None,
                  usage_sink: Callable[[dict], None] | None = None,
                  clock: Callable[[], float] = time.time,
                  rng: random.Random | None = None) -> FastAPI:
    app = FastAPI(title="resolver-gateway", docs_url=None, redoc_url=None, openapi_url=None)
    windows = FixedWindow(clock)
    rng = rng or random.Random()
    primary = primary or httpx.AsyncClient(base_url=policy.primary_url, timeout=policy.timeout_s)
    if shadow is None and policy.shadow.url:
        shadow = httpx.AsyncClient(base_url=policy.shadow.url, timeout=policy.shadow.timeout_s)
    app.state.stats = Counter()
    app.state.pending = set()

    def record(team: str, request: Request, status: int, t0: float, **extra) -> None:
        rec = {"ts": datetime.fromtimestamp(clock(), UTC).isoformat(), "team": team,
               "method": request.method, "path": request.url.path, "status": status,
               "latency_ms": round((time.perf_counter() - t0) * 1000, 2), **extra}
        app.state.stats[f"{team}:{status}"] += 1
        if usage_sink is not None:
            try:
                usage_sink(rec)
            except Exception:  # noqa: BLE001 - metering must not fail the request
                log.warning("usage sink failed", exc_info=True)

    async def mirror(path: str, query: list, body: bytes, headers: dict) -> None:
        try:
            r = await shadow.post(path, params=query, content=body, headers=headers)
            app.state.stats[f"shadow:{r.status_code}"] += 1
        except httpx.HTTPError:
            app.state.stats["shadow:error"] += 1

    async def drain() -> None:  # tests / simulations: wait for in-flight shadow calls
        # done-callbacks that discard finished tasks run on a later loop turn, so wait only on
        # live tasks (awaiting already-finished ones never yields: a busy loop)
        while live := [t for t in app.state.pending if not t.done()]:
            await asyncio.gather(*live, return_exceptions=True)

    app.state.drain = drain

    @app.get("/health")
    async def health():
        return {"status": "ok", "teams": [t.name for t in policy.teams],
                "shadow": bool(shadow), "shadow_sample": policy.shadow.sample}

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def proxy(path: str, request: Request):
        t0 = time.perf_counter()
        key = request.headers.get(KEY_HEADER) or request.query_params.get("subscription-key", "")
        team = policy.team_for_key(key)
        if team is None:
            record("anonymous", request, 401, t0, blocked="key")
            return _error(401, "Access denied due to missing or invalid subscription key.")

        ok, rate_left, retry = windows.hit(f"rate:{team.name}", team.rate_limit_calls,
                                           team.rate_limit_period_s)
        if not ok:
            record(team.name, request, 429, t0, blocked="rate_limit")
            return _error(429, f"Rate limit is exceeded. Try again in {retry} seconds.",
                          {"Retry-After": str(retry)})
        ok, quota_left, _ = windows.hit(f"quota:{team.name}", team.quota_calls, DAY_S)
        if not ok:
            record(team.name, request, 403, t0, blocked="call_quota")
            return _error(403, "Out of call volume quota.")

        body = await request.body()
        query = [(k, v) for k, v in request.query_params.multi_items()
                 if k != "subscription-key"]
        headers = {k: v for k, v in request.headers.items() if k.lower() not in _STRIP}
        headers.setdefault("x-request-id", str(uuid.uuid4()))
        headers.update({"x-team": team.name, "x-team-token-budget": str(team.token_budget)})
        if policy.gateway_secret:
            headers["x-gateway-secret"] = policy.gateway_secret

        try:
            r = await primary.request(request.method, "/" + path, params=query, content=body,
                                      headers=headers)
        except httpx.HTTPError as e:
            record(team.name, request, 502, t0, blocked="backend", error=type(e).__name__)
            return _error(502, "Backend unavailable.")

        # mirror only traffic production actually served (2xx): a request the primary rejected
        # (token budget, validation) would only burn shadow capacity and leave an unpaired row
        mirrored = (shadow is not None and 200 <= r.status_code < 300
                    and request.method == "POST" and request.url.path in policy.shadow.paths
                    and rng.random() < policy.shadow.sample)
        if mirrored:
            task = asyncio.create_task(mirror(request.url.path, query, body,
                                              {**headers, "x-shadow": "1"}))
            app.state.pending.add(task)
            task.add_done_callback(app.state.pending.discard)

        out = {k: r.headers[k] for k in _PASS_BACK if k in r.headers}
        out.update({"x-request-id": headers["x-request-id"],
                    "x-ratelimit-remaining": str(rate_left),
                    "x-quota-remaining": str(quota_left)})
        record(team.name, request, r.status_code, t0, request_id=headers["x-request-id"],
               llm_tokens=int(r.headers.get("x-llm-tokens", 0) or 0), mirrored=mirrored,
               blocked="token_budget" if r.status_code == 403 else None)
        return Response(r.content, r.status_code, headers=out)

    return app


def blob_usage_sink(store) -> Callable[[dict], None]:
    """Usage log next to the inference log: gateway/usage/dt=YYYY-MM-DD/gateway.jsonl.
    Synchronous: fine for the local stand-in (filesystem / Azurite); in Azure, APIM logs to
    Application Insights instead and this code does not run."""
    def sink(rec: dict) -> None:
        store.append_line(f"gateway/usage/dt={rec['ts'][:10]}/gateway.jsonl", json.dumps(rec))
    return sink
