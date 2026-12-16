"""HTTP API. Runs as a Container App behind APIM in M4/M5.

GET  /health         liveness + whether models loaded
GET  /version        model versions (APIM shadow comparison keys off these)
POST /v1/extract     notice text -> structured fields
POST /v1/score       shipment + notice -> breach probability only (cheap path)
POST /v1/triage      full decision, options + citations when routed to the agent
POST /v1/feedback    coordinator correction/approval -> label store
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from resolver import __version__
from resolver.schemas import ExtractionResult, Feedback, TriageRequest, TriageResult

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


app = FastAPI(title="Disruption Resolver", version=__version__, lifespan=lifespan)


def _svc(request: Request):
    svc = getattr(request.app.state, "service", None)
    if svc is None:
        err = getattr(request.app.state, "load_error", "")
        raise HTTPException(503, f"models not loaded: {err}")
    return svc


@app.get("/health")
def health(request: Request):
    svc = getattr(request.app.state, "service", None)
    return {"status": "ok" if svc else "degraded",
            "error": None if svc else getattr(request.app.state, "load_error", None)}


@app.get("/version")
def version(request: Request):
    svc = _svc(request)
    return {"app": __version__, "breach_model": svc.breach.version,
            "extractor": f"{svc.extractor.backend}:{svc.extractor.model_version}"}


@app.post("/v1/extract", response_model=ExtractionResult)
def extract(body: ExtractRequest, request: Request):
    return _svc(request).extractor.extract(body.text)


@app.post("/v1/score", response_model=ScoreResponse)
def score(body: TriageRequest, request: Request):
    svc = _svc(request)
    ext, _, prob = svc.score(body)
    return ScoreResponse(breach_probability=round(prob, 4),
                         breach_model_version=svc.breach.version, extraction=ext)


@app.post("/v1/triage", response_model=TriageResult)
def triage(body: TriageRequest, request: Request):
    return _svc(request).triage(body)


@app.post("/v1/feedback", status_code=202)
def feedback(body: Feedback, request: Request):
    return {"stored": _svc(request).record_feedback(body)}
