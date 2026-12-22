"""Data contracts shared by the simulator, training code and the API.

One schema module = one source of truth for train/serve parity: the breach model is trained on
features built from `Shipment` + `Extraction` by exactly the code path the API uses.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from resolver.taxonomy import Mode, Reason


class Shipment(BaseModel):
    shipment_id: str
    carrier: str
    mode: Mode
    origin: str  # UN/LOCODE
    destination: str
    via: str | None = None  # transshipment port, if any
    priority: Literal["standard", "express", "critical"] = "standard"
    cargo_value_usd: float = Field(ge=0)
    weight_kg: float = Field(gt=0)
    departed_at: datetime
    planned_transit_hours: float = Field(gt=0)
    sla_hours: float = Field(gt=0)  # contractual delivery window from departure


class Notice(BaseModel):
    """An unstructured carrier/customs/telemetry update about one shipment."""

    notice_id: str
    shipment_id: str
    received_at: datetime
    source: Literal["carrier_email", "edi_status", "customs", "iot", "weather_feed"]
    text: str


class Extraction(BaseModel):
    """Structured fields pulled from a notice. This is the SLM's output contract."""

    reason_code: Reason = Reason.UNKNOWN
    port: str | None = None
    est_delay_hours: float | None = Field(default=None, ge=0)
    hold_code: str | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)

    @field_validator("port")
    @classmethod
    def _upper_port(cls, v: str | None) -> str | None:
        return v.upper() if v else v


class ExtractionResult(BaseModel):
    extraction: Extraction
    backend: str
    model_version: str
    parse_ok: bool = True
    latency_ms: float = 0.0
    tokens: int = 0  # LLM prompt+completion tokens spent (0 for rules); metered per team (M5)


class RouteOption(BaseModel):
    option_id: str
    kind: Literal["wait", "reroute_port", "air_split", "expedite_customs"]
    description: str
    path: list[str]
    eta_hours: float
    added_cost_usd: float
    expected_penalty_usd: float
    total_score_usd: float
    feasible: bool = True
    notes: list[str] = []


class Citation(BaseModel):
    doc_id: str
    title: str
    snippet: str
    score: float


class TriageResult(BaseModel):
    request_id: str
    shipment_id: str
    notice_id: str
    extraction: ExtractionResult
    breach_probability: float
    breach_model_version: str
    risk_tier: Literal["low", "medium", "high"]
    route: Literal["log_only", "monitor", "agent"]
    options: list[RouteOption] = []
    citations: list[Citation] = []
    explanation: str | None = None
    status: Literal["closed", "watching", "pending_approval"] = "closed"


class TriageRequest(BaseModel):
    shipment: Shipment
    notice: Notice
    hours_since_departure: float = Field(default=0.0, ge=0)


class Feedback(BaseModel):
    """Human review: corrected extraction and/or approved option. Becomes training labels."""

    request_id: str
    reviewer: str
    corrected_extraction: Extraction | None = None
    approved_option_id: str | None = None
    comment: str | None = None
