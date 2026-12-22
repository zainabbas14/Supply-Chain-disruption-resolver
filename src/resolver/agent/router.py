"""Triage orchestration: extract -> score -> route -> (plan + retrieve + explain) -> log.

Cheap path for most traffic (rules/SLM + LightGBM, no retrieval, no LLM); the agent path only
for high-risk or unreadable-and-expensive notices. Every decision is logged with model versions
so M6 can compute drift and M7 can join matured labels back to predictions.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from resolver.adapters.blob import BlobStore
from resolver.agent.explain import template_explanation
from resolver.agent.rag import Retriever, build_query
from resolver.agent.routes import RouteOptimizer
from resolver.config import Settings
from resolver.data.features import feature_row, to_frame
from resolver.extract.base import Extractor
from resolver.models.breach import BreachModelBundle
from resolver.schemas import Feedback, TriageRequest, TriageResult
from resolver.taxonomy import Reason

_WORKER_ID = f"{socket.gethostname()}-{os.getpid()}"
log = logging.getLogger("resolver.router")


class TriageService:
    def __init__(
        self,
        extractor: Extractor,
        breach: BreachModelBundle,
        optimizer: RouteOptimizer,
        retriever: Retriever,
        blob: BlobStore,
        settings: Settings,
        explainer: Callable | None = None,
        shadow: Extractor | None = None,
    ):
        self.extractor = extractor
        self.breach = breach
        self.optimizer = optimizer
        self.retriever = retriever
        self.blob = blob
        self.s = settings
        self.explain = explainer or template_explanation
        # Cheap rule extractor run next to the SLM. Their disagreement rate is a label-free drift
        # signal: ~9% on baseline traffic vs 68-100% on unseen disruption types (M2.1 eval).
        # Needed because the SLM never answers UNKNOWN, so UNKNOWN-rate goes blind once it ships.
        self.shadow = shadow

    def score(self, req: TriageRequest):
        ext = self.extractor.extract(req.notice.text)
        row = feature_row(req.shipment, ext.extraction, req.hours_since_departure)
        prob = float(self.breach.predict_proba(to_frame([row]))[0])
        return ext, row, prob

    def _tier(self, prob: float) -> str:
        if prob >= self.s.high_risk_threshold:
            return "high"
        if prob >= self.s.medium_risk_threshold:
            return "medium"
        return "low"

    def triage(self, req: TriageRequest) -> TriageResult:
        t0 = time.perf_counter()
        ext, row, prob = self.score(req)
        shadow_reason = (self.shadow.extract(req.notice.text).extraction.reason_code.value
                         if self.shadow is not None else None)
        tier = self._tier(prob)
        unreadable_and_valuable = (
            ext.extraction.reason_code is Reason.UNKNOWN
            and req.shipment.cargo_value_usd >= self.s.unknown_extraction_escalate_value_usd
        )
        route = "agent" if tier == "high" or unreadable_and_valuable else (
            "monitor" if tier == "medium" else "log_only")

        result = TriageResult(
            request_id=str(uuid.uuid4()), shipment_id=req.shipment.shipment_id,
            notice_id=req.notice.notice_id, extraction=ext, breach_probability=round(prob, 4),
            breach_model_version=self.breach.version, risk_tier=tier, route=route,
            status={"agent": "pending_approval", "monitor": "watching"}.get(route, "closed"),
        )
        if route == "agent":
            result.options = self.optimizer.options(
                req.shipment, ext.extraction, req.hours_since_departure)
            result.citations = self.retriever.search(build_query(req.shipment, ext.extraction))
            result.explanation = self.explain(ext, prob, result.options, result.citations)

        self._log(req, result, row, (time.perf_counter() - t0) * 1000, shadow_reason)
        return result

    def record_feedback(self, fb: Feedback) -> str:
        now = datetime.now(UTC)
        key = f"feedback/dt={now:%Y-%m-%d}/{_WORKER_ID}.jsonl"
        record = {"ts": now.isoformat(), **fb.model_dump(mode="json")}
        self.blob.append_line(key, json.dumps(record))
        return key

    def _log(self, req: TriageRequest, res: TriageResult, row: dict, latency_ms: float,
             shadow_reason: str | None = None) -> None:
        """One JSON line per decision: inputs, features, outputs, versions. This is the
        production inference dataset M6 monitors (Azure: append blobs in the private account)."""
        now = datetime.now(UTC)
        record = {
            "ts": now.isoformat(),
            "request_id": res.request_id,
            "shipment_id": res.shipment_id,
            "notice_id": res.notice_id,
            "notice_text": req.notice.text,
            "notice_source": req.notice.source,
            # event time: monitoring windows by when the notice happened, not when we processed it
            # (replays, backfills and queue lag would otherwise smear drift across windows)
            "received_at": req.notice.received_at.isoformat(),
            "cargo_value_usd": req.shipment.cargo_value_usd,
            "features": {k: (None if v != v else v) for k, v in row.items()},  # NaN -> null
            "extraction": res.extraction.model_dump(mode="json"),
            "breach_probability": res.breach_probability,
            "breach_model_version": res.breach_model_version,
            "risk_tier": res.risk_tier,
            "route": res.route,
            "top_option": res.options[0].kind if res.options else None,
            "shadow_reason": shadow_reason,
            "shadow_disagrees": None if shadow_reason is None
            else shadow_reason != res.extraction.extraction.reason_code.value,
            "latency_ms": round(latency_ms, 2),
        }
        try:  # logging must never fail a triage - but it must not fail silently either
            prefix = self.s.inference_log_prefix
            self.blob.append_line(f"{prefix}/dt={now:%Y-%m-%d}/{_WORKER_ID}.jsonl",
                                  json.dumps(record, default=str))
        except Exception:  # noqa: BLE001
            log.warning("inference log write failed for %s", res.request_id, exc_info=True)
