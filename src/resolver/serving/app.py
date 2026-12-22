"""HTTP API. Runs as a Container App behind APIM in M4/M5.

GET  /health         liveness + whether models loaded
GET  /version        model versions (APIM shadow comparison keys off these)
POST /v1/extract     notice text -> structured fields
POST /v1/score       shipment + notice -> breach probability only (cheap path)
POST /v1/triage      full decision, options + citations when routed to the agent
POST /v1/feedback    coordinator correction/approval -> label store

Behind the gateway (M5): requests must carry the gateway secret when one is configured; each
team's LLM token budget is enforced here (serving/metering.py). Every response reports the tokens
it spent in `x-llm-tokens`, which the gateway logs for per-team cost showback.
"""

from __future__ import annotations

import hmac
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from resolver import __version__
from resolver.schemas import ExtractionResult, Feedback, TriageRequest, TriageResult
from resolver.serving.metering import TokenMeter

log = logging.getLogger("resolver.api")


class ExtractRequest(BaseModel):
    text: str


class ScoreResponse(BaseModel):
    breach_probability: float
    breach_model_version: str
    extraction: ExtractionResult


@asynccontextmanager
async def lifespan(app: FastAPI):
    if getattr(app.state, "service", None) is None:  # tests inject a service
        try:
            from resolver.serving.factory import build_service

            app.state.service = build_service()
            app.state.load_error = None
        except Exception as e:  # noqa: BLE001 - surface in /health instead of crash-looping
            log.exception("model load failed")
            app.state.service, app.state.load_error = None, repr(e)
    yield


router = APIRouter()
_OPEN_PATHS = {"/health", "/docs", "/openapi.json"}


def _settings(request: Request):
    from resolver.config import get_settings

    return getattr(request.app.state, "settings", None) or get_settings()


async def _usage(request: Request, team: str, status: int, tokens: int, t0: float,
                 blocked: str | None = None) -> None:
    """One line per non-shadow API call: team, status, LLM tokens. The authoritative token
    record (tokens are spent here); per-team showback works the same behind the local gateway
    and behind APIM, which never sees the API -> llama calls."""
    svc = getattr(request.app.state, "service", None)
    if svc is None:
        return
    now = datetime.now(UTC)
    rec = {"ts": now.isoformat(), "team": team, "method": request.method,
           "path": request.url.path, "status": status, "llm_tokens": tokens, "blocked": blocked,
           "latency_ms": round((time.perf_counter() - t0) * 1000, 2)}
    try:
        await run_in_threadpool(svc.blob.append_line,
                                f"usage/dt={now:%Y-%m-%d}/api.jsonl", json.dumps(rec))
    except Exception:  # noqa: BLE001 - metering must not fail the request
        log.warning("usage log write failed", exc_info=True)


async def gateway_and_token_budget(request: Request, call_next):
    if request.url.path in _OPEN_PATHS:
        return await call_next(request)
    t0 = time.perf_counter()
    secret = _settings(request).gateway_secret
    if secret and not hmac.compare_digest(request.headers.get("x-gateway-secret", ""), secret):
        return JSONResponse({"detail": "requests must come through the gateway"}, 401)
    team = request.headers.get("x-team", "direct")
    budget = int(request.headers.get("x-team-token-budget", "0") or 0)
    shadow = request.headers.get("x-shadow") == "1"  # mirrored copy: platform cost, not team's
    meter: TokenMeter = request.app.state.meter
    if budget and not shadow and meter.used(team) >= budget:
        await _usage(request, team, 403, 0, t0, blocked="token_budget")
        return JSONResponse({"detail": f"daily LLM token budget exhausted for team {team!r}"},
                            403, headers={"x-tokens-remaining": "0"})
    request.state.llm_tokens = 0
    response = await call_next(request)
    tokens = int(getattr(request.state, "llm_tokens", 0))
    response.headers["x-llm-tokens"] = str(tokens)
    if not shadow:
        meter.charge(team, tokens)
        if budget:
            response.headers["x-tokens-remaining"] = str(meter.remaining(team, budget))
        if request.method == "POST":
            await _usage(request, team, response.status_code, tokens, t0)
    return response


def _svc(request: Request):
    svc = getattr(request.app.state, "service", None)
    if svc is None:
        err = getattr(request.app.state, "load_error", "")
        raise HTTPException(503, f"models not loaded: {err}")
    return svc


@router.get("/health")
def health(request: Request):
    svc = getattr(request.app.state, "service", None)
    return {"status": "ok" if svc else "degraded",
            "error": None if svc else getattr(request.app.state, "load_error", None)}


@router.get("/version")
def version(request: Request):
    svc = _svc(request)
    return {"app": __version__, "breach_model": svc.breach.version,
            "extractor": f"{svc.extractor.backend}:{svc.extractor.model_version}"}


@router.post("/v1/extract", response_model=ExtractionResult)
def extract(body: ExtractRequest, request: Request):
    res = _svc(request).extractor.extract(body.text)
    request.state.llm_tokens = res.tokens
    return res


@router.post("/v1/score", response_model=ScoreResponse)
def score(body: TriageRequest, request: Request):
    svc = _svc(request)
    ext, _, prob = svc.score(body)
    request.state.llm_tokens = ext.tokens
    return ScoreResponse(breach_probability=round(prob, 4),
                         breach_model_version=svc.breach.version, extraction=ext)


@router.post("/v1/triage", response_model=TriageResult)
def triage(body: TriageRequest, request: Request):
    res = _svc(request).triage(body)
    request.state.llm_tokens = res.extraction.tokens
    return res


@router.post("/v1/feedback", status_code=202)
def feedback(body: Feedback, request: Request):
    return {"stored": _svc(request).record_feedback(body)}


def create_app(service=None, settings=None) -> FastAPI:
    """One app per instance: the production API and a shadow revision in the same process
    (gateway simulation) each get their own service, settings and token meter."""
    a = FastAPI(title="Disruption Resolver", version=__version__, lifespan=lifespan)
    a.state.meter = TokenMeter()
    a.state.service, a.state.settings = service, settings
    a.middleware("http")(gateway_and_token_budget)
    a.include_router(router)
    return a


app = create_app()
