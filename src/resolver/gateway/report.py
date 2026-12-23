"""Per-team showback from the gateway usage log, and primary-vs-shadow comparison from the two
inference logs (production `inference/`, shadow revision `shadow/`)."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from resolver.adapters.blob import BlobStore


def _lines(store: BlobStore, prefix: str) -> list[dict]:
    rows = []
    for key in store.list(prefix):
        if key.endswith(".jsonl"):
            rows += [json.loads(x) for x in store.get(key).decode("utf-8").splitlines()
                     if x.strip()]
    return rows


def load_usage(store: BlobStore, source: str = "gateway") -> pd.DataFrame:
    """source="gateway": the local gateway's log (every call incl. 401/429/403 at the edge).
    source="api": the API's own log (`usage/`) - the one that exists behind APIM in Azure,
    where edge rejections are in APIM Analytics instead."""
    df = pd.DataFrame(_lines(store, "gateway/usage/" if source == "gateway" else "usage/"))
    for col, default in (("llm_tokens", 0), ("blocked", None), ("mirrored", False)):
        if col not in df:
            df[col] = default
    return df


def showback(usage: pd.DataFrame, cost_per_1k_tokens: float = 0.0,
             cost_per_call: float = 0.0) -> pd.DataFrame:
    """Calls, blocks by reason, LLM tokens and an estimated cost per team. The cost is showback
    (an allocation of a shared, self-hosted model's running cost by tokens), not a bill."""
    if usage.empty:
        return pd.DataFrame()
    u = usage.copy()
    u["llm_tokens"] = u["llm_tokens"].fillna(0).astype(int)
    u["ok"] = u["status"].between(200, 299)
    g = u.groupby("team")
    out = pd.DataFrame({
        "calls": g.size(),
        "ok": g["ok"].sum(),
        "rate_limited_429": g.apply(lambda d: int((d.blocked == "rate_limit").sum())),
        "call_quota_403": g.apply(lambda d: int((d.blocked == "call_quota").sum())),
        "token_budget_403": g.apply(lambda d: int((d.blocked == "token_budget").sum())),
        "llm_tokens": g["llm_tokens"].sum(),
        "p95_latency_ms": g["latency_ms"].quantile(0.95).round(0),
        "mirrored": g["mirrored"].apply(lambda s: int(s.fillna(False).astype(bool).sum())),
    })
    out["token_share"] = (out["llm_tokens"] / max(1, out["llm_tokens"].sum())).round(3)
    out["est_cost_usd"] = (out["llm_tokens"] / 1000 * cost_per_1k_tokens
                           + out["ok"] * cost_per_call).round(4)
    return out.reset_index()


def _decisions(store: BlobStore, prefix: str) -> pd.DataFrame:
    rows = [{"notice_id": r["notice_id"], "ts": r["ts"],
             "reason": r["extraction"]["extraction"]["reason_code"],
             "model": r["extraction"].get("model_version"),
             "backend": r["extraction"].get("backend"), "tier": r["risk_tier"],
             "route": r["route"], "latency_ms": r["latency_ms"]}
            for r in _lines(store, prefix + "/")]
    df = pd.DataFrame(rows, columns=["notice_id", "ts", "reason", "model", "backend", "tier",
                                     "route", "latency_ms"])
    return df.sort_values("ts").drop_duplicates("notice_id", keep="last")


def shadow_comparison(store: BlobStore, primary_prefix: str = "inference",
                      shadow_prefix: str = "shadow", max_fallback: float = 0.05) -> dict:
    """Pair every mirrored notice with the production decision for the same notice.

    A side that is meant to run the SLM but fell back to the rule extractor (llama timed out or
    was down) is not the model under test. Those rows are counted, excluded from agreement, and a
    fallback rate above `max_fallback` marks the comparison invalid - otherwise a broken shadow
    looks like a model that "disagrees 15% of the time"."""
    p, s = _decisions(store, primary_prefix), _decisions(store, shadow_prefix)
    m = p.merge(s, on="notice_id", suffixes=("_primary", "_shadow"))
    if m.empty:
        return {"paired": 0}
    llm_sides = [side for side in ("primary", "shadow") if (m[f"backend_{side}"] == "llm").any()]
    fallback = {side: round(float((m[f"backend_{side}"] != "llm").mean()), 3)
                for side in llm_sides}
    clean = m
    for side in llm_sides:
        clean = clean[clean[f"backend_{side}"] == "llm"]
    out = {
        "paired": int(len(m)),
        "llm_fallback_rate": fallback,
        "valid": all(v <= max_fallback for v in fallback.values()),
        "compared": int(len(clean)),
    }
    if clean.empty:
        return out
    diff = clean[clean.reason_primary != clean.reason_shadow]
    pairs = (diff.groupby(["reason_primary", "reason_shadow"]).size()
             .sort_values(ascending=False).head(5))
    return {
        **out,
        "primary_model": clean.model_primary.mode().iat[0],
        "shadow_model": clean.model_shadow.mode().iat[0],
        "reason_agreement": round(float((clean.reason_primary == clean.reason_shadow).mean()), 3),
        "tier_agreement": round(float((clean.tier_primary == clean.tier_shadow).mean()), 3),
        "route_agreement": round(float((clean.route_primary == clean.route_shadow).mean()), 3),
        "top_disagreements": [f"{a} -> {b}: {n}" for (a, b), n in pairs.items()],
        "p50_latency_ms": {"primary": float(np.median(m.latency_ms_primary)),
                           "shadow": float(np.median(m.latency_ms_shadow))},
    }
