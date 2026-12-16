"""Field-level extractor evaluation against simulator ground truth.

Metrics (all reported overall and per drift_tag):
  reason_acc, reason_macro_f1, port_acc, hold_acc, delay_within_10pct, unknown_rate,
  parse_fail_rate, p50/p95 latency.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from sklearn.metrics import f1_score

from resolver.extract.base import Extractor


def _eq(a, b) -> bool:
    na = a is None or (isinstance(a, float) and math.isnan(a))
    nb = b is None or (isinstance(b, float) and math.isnan(b))
    return (na and nb) or (not na and not nb and a == b)


def _delay_ok(pred, gt) -> bool:
    if gt is None or (isinstance(gt, float) and math.isnan(gt)):
        return pred is None
    return pred is not None and abs(pred - gt) <= 0.1 * max(gt, 1.0)


def run_extractor(extractor: Extractor, notices: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for r in notices.to_dict("records"):
        res = extractor.extract(r["text"])
        e = res.extraction
        rows.append({
            "notice_id": r["notice_id"], "drift_tag": r.get("drift_tag", "baseline"),
            "gt_reason": r["gt_reason_code"], "pred_reason": e.reason_code.value,
            "port_ok": _eq(e.port, r["gt_port"]) if r["gt_reason_code"] != "NONE" else True,
            "hold_ok": _eq(e.hold_code, r["gt_hold_code"]),
            "delay_ok": _delay_ok(e.est_delay_hours, r["gt_est_delay_hours"]),
            "confidence": e.confidence, "parse_ok": res.parse_ok, "latency_ms": res.latency_ms,
        })
    return pd.DataFrame(rows)


def summarize(pred: pd.DataFrame) -> dict[str, float]:
    if pred.empty:
        return {}
    return {
        "n": int(len(pred)),
        "reason_acc": float((pred.gt_reason == pred.pred_reason).mean()),
        "reason_macro_f1": float(
            f1_score(pred.gt_reason, pred.pred_reason, average="macro", zero_division=0)
        ),
        "port_acc": float(pred.port_ok.mean()),
        "hold_acc": float(pred.hold_ok.mean()),
        "delay_within_10pct": float(pred.delay_ok.mean()),
        "unknown_rate": float((pred.pred_reason == "UNKNOWN").mean()),
        "parse_fail_rate": float((~pred.parse_ok).mean()),
        "latency_p50_ms": float(np.percentile(pred.latency_ms, 50)),
        "latency_p95_ms": float(np.percentile(pred.latency_ms, 95)),
    }


def evaluate(extractor: Extractor, notices: pd.DataFrame) -> dict[str, dict[str, float]]:
    pred = run_extractor(extractor, notices)
    out = {"overall": summarize(pred)}
    for tag, part in pred.groupby("drift_tag"):
        out[str(tag)] = summarize(part)
    return out
