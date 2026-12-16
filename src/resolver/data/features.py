"""Feature builder shared by training and serving (train/serve parity).

Categorical vocabularies are FIXED from the taxonomy rather than learned from data, so a value
the model never saw in training (e.g. LABOR_STRIKE, CH7) is still a valid category at inference
instead of crashing or silently becoming NaN. The model just has no learned split for it - which
is the miscalibration M6 is supposed to catch.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from resolver.schemas import Extraction, Shipment
from resolver.taxonomy import ALL_HOLD_CODES, CARRIERS, PORTS, PRIORITIES, Mode, Reason

CATEGORIES: dict[str, list[str]] = {
    "mode": [m.value for m in Mode],
    "carrier": list(CARRIERS),
    "priority": list(PRIORITIES),
    "origin": list(PORTS),
    "destination": list(PORTS),
    "reason_code": [r.value for r in Reason],
    "hold_code": ["NONE", *ALL_HOLD_CODES],
    "event_port": ["NONE", *PORTS],
}
NUMERIC: list[str] = [
    "planned_transit_hours",
    "sla_hours",
    "slack_hours",
    "slack_ratio",
    "log_cargo_value",
    "log_weight",
    "hours_since_departure",
    "progress",
    "est_delay_hours",
    "delay_over_slack",
    "has_estimate",
    "extraction_confidence",
    "event_port_on_route",
]
FEATURES = list(CATEGORIES) + NUMERIC


def feature_row(ship: Shipment, ext: Extraction, hours_since_departure: float) -> dict:
    slack = ship.sla_hours - ship.planned_transit_hours
    est = ext.est_delay_hours
    route = {ship.origin, ship.destination, ship.via}
    return {
        "mode": ship.mode.value,
        "carrier": ship.carrier,
        "priority": ship.priority,
        "origin": ship.origin,
        "destination": ship.destination,
        "reason_code": ext.reason_code.value,
        "hold_code": ext.hold_code or "NONE",
        "event_port": ext.port or "NONE",
        "planned_transit_hours": ship.planned_transit_hours,
        "sla_hours": ship.sla_hours,
        "slack_hours": slack,
        "slack_ratio": slack / ship.planned_transit_hours,
        "log_cargo_value": math.log1p(ship.cargo_value_usd),
        "log_weight": math.log1p(ship.weight_kg),
        "hours_since_departure": hours_since_departure,
        "progress": hours_since_departure / ship.planned_transit_hours,
        "est_delay_hours": np.nan if est is None else est,
        "delay_over_slack": np.nan if est is None else est / max(slack, 1.0),
        "has_estimate": float(est is not None),
        "extraction_confidence": ext.confidence,
        "event_port_on_route": float(ext.port in route) if ext.port else 0.0,
    }


def to_frame(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=FEATURES)
    for col, cats in CATEGORIES.items():
        vals = df[col].where(df[col].isin(cats), other=None)
        df[col] = pd.Categorical(vals, categories=cats)
    for col in NUMERIC:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    return df


def build_training_frame(tables: dict[str, pd.DataFrame], extractor) -> pd.DataFrame:
    """Join sim tables, run the *production* extractor over notice text (not ground truth), and
    build features. Training on extractor output means the model learns from the same noisy
    inputs it will get in serving."""
    ships = tables["shipments"].set_index("shipment_id")
    out = tables["outcomes"].set_index("shipment_id")
    rows, meta = [], []
    for n in tables["notices"].to_dict("records"):
        s = ships.loc[n["shipment_id"]].to_dict()
        s["shipment_id"] = n["shipment_id"]
        s["via"] = s["via"] if isinstance(s["via"], str) else None
        ship = Shipment(**s)
        ext = extractor.extract(n["text"]).extraction
        rows.append(feature_row(ship, ext, float(n["hours_since_departure"])))
        o = out.loc[n["shipment_id"]]
        meta.append({
            "notice_id": n["notice_id"],
            "received_at": n["received_at"],
            "label_available_at": o["label_available_at"],
            "breached": bool(o["breached"]),
            "drift_tag": n.get("drift_tag", "baseline"),
        })
    return pd.concat([to_frame(rows), pd.DataFrame(meta)], axis=1)
