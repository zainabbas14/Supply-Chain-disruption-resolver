"""Read the production inference log (what the API wrote) and the label feed (what happened).

Monitoring only ever sees what production saw: decisions from blob storage, and outcomes that
have *matured* (label_available_at <= as_of). No ground-truth extraction, no future labels.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from resolver.adapters.blob import BlobStore

DECISION_COLUMNS = [
    "request_id", "received_at", "notice_id", "shipment_id", "notice_text", "reason",
    "confidence", "backend", "parse_ok", "shadow_reason", "shadow_disagrees",
    "breach_probability", "breach_model_version", "risk_tier", "route", "cargo_value_usd",
]


def _flatten(rec: dict) -> dict:
    ext = rec.get("extraction") or {}
    inner = ext.get("extraction") or {}
    return {
        "request_id": rec.get("request_id"),
        "received_at": rec.get("received_at") or rec.get("ts"),
        "notice_id": rec.get("notice_id"),
        "shipment_id": rec.get("shipment_id"),
        "notice_text": rec.get("notice_text", ""),
        "reason": inner.get("reason_code"),
        "confidence": inner.get("confidence"),
        "backend": ext.get("backend"),
        "parse_ok": ext.get("parse_ok", True),
        "shadow_reason": rec.get("shadow_reason"),
        "shadow_disagrees": rec.get("shadow_disagrees"),
        "breach_probability": rec.get("breach_probability"),
        "breach_model_version": rec.get("breach_model_version"),
        "risk_tier": rec.get("risk_tier"),
        "route": rec.get("route"),
        "cargo_value_usd": rec.get("cargo_value_usd"),
    }


def load_decisions(store: BlobStore, prefix: str = "inference/") -> pd.DataFrame:
    rows = []
    for key in store.list(prefix):
        if not key.endswith(".jsonl"):
            continue
        for line in store.get(key).decode("utf-8").splitlines():
            if line.strip():
                rows.append(_flatten(json.loads(line)))
    df = pd.DataFrame(rows, columns=DECISION_COLUMNS)
    if df.empty:
        return df
    df["received_at"] = pd.to_datetime(df["received_at"], format="ISO8601")
    if df["received_at"].dt.tz is not None:
        df["received_at"] = df["received_at"].dt.tz_convert(None)
    return df.sort_values("received_at").reset_index(drop=True)


def load_outcomes(path: str | Path) -> pd.DataFrame:
    """Label feed. Here: the simulator's outcomes table; in production: the TMS/carrier feed."""
    df = pd.read_parquet(path)[["shipment_id", "breached", "label_available_at"]]
    df["label_available_at"] = pd.to_datetime(df["label_available_at"])
    return df


def matured(decisions: pd.DataFrame, outcomes: pd.DataFrame, as_of: pd.Timestamp) -> pd.DataFrame:
    """Decisions whose real outcome is known *as of* `as_of`. Everything else is invisible."""
    known = outcomes[outcomes["label_available_at"] <= as_of]
    return decisions.merge(known, on="shipment_id", how="inner")
