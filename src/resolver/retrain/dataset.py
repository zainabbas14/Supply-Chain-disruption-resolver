"""Build the retraining set and the holdouts the promotion gate uses.

Sources
- the original training frame (baseline period), minus its final 10%: that tail is the
  champion's untouched test split, so it stays out of training and becomes the *baseline
  holdout* both models are scored on (no-regression check)
- production decisions: the features exactly as they were served (read back from the inference
  log, so retraining sees what serving saw - no recomputation skew), labelled with outcomes that
  have matured by `as_of`

Time split for production data - by when the OUTCOME became known, not when the notice arrived
  outcomes learned before `holdout_start`        -> train
  outcomes learned in [holdout_start, as_of)     -> recent holdout
  outcomes not known by `as_of`                  -> invisible
With delayed labels this is the only honest split: it replays exactly what the system knew at
each point in time. (Splitting by notice arrival was the first version; it left the holdout empty
because the drifted shipments - long voyages - are the last to get outcomes.)
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import pandas as pd

from resolver.adapters.blob import BlobStore
from resolver.data.features import FEATURES, to_frame
from resolver.models.breach import temporal_split
from resolver.monitoring.data import matured
from resolver.monitoring.policy import suspect_mask


def load_served_features(store: BlobStore, prefix: str = "inference/") -> pd.DataFrame:
    """One row per logged decision: served features + identifiers + what the extractor said."""
    feats, meta = [], []
    for key in store.list(prefix):
        if not key.endswith(".jsonl"):
            continue
        for line in store.get(key).decode("utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            f = r.get("features")
            if not f:
                continue
            inner = (r.get("extraction") or {}).get("extraction") or {}
            feats.append(f)
            meta.append({
                "shipment_id": r["shipment_id"], "notice_id": r["notice_id"],
                "received_at": r.get("received_at") or r.get("ts"),
                "reason": inner.get("reason_code"), "confidence": inner.get("confidence"),
                "shadow_disagrees": r.get("shadow_disagrees"),
                "served_probability": r.get("breach_probability"),
                "served_model_version": r.get("breach_model_version"),
            })
    if not feats:
        return pd.DataFrame(columns=[*FEATURES, "shipment_id", "received_at"])
    df = pd.concat([to_frame(feats), pd.DataFrame(meta)], axis=1)
    df["received_at"] = pd.to_datetime(df["received_at"], format="ISO8601")
    if df["received_at"].dt.tz is not None:
        df["received_at"] = df["received_at"].dt.tz_convert(None)
    return df.sort_values("received_at").reset_index(drop=True)


@dataclass
class RetrainData:
    train: pd.DataFrame
    recent_holdout: pd.DataFrame
    baseline_holdout: pd.DataFrame
    stats: dict


def build(baseline_frame: pd.DataFrame, served: pd.DataFrame, outcomes: pd.DataFrame,
          as_of, holdout_days: int = 7, since=None,
          production_weight: float = 4.0) -> RetrainData:
    as_of = pd.Timestamp(as_of)
    holdout_start = as_of - pd.Timedelta(days=holdout_days)

    # baseline: keep the champion's test split out of training -> fair no-regression holdout
    tr, es, cal, te = temporal_split(baseline_frame)
    base_train = pd.concat([tr, es, cal])
    base_holdout = te

    prod = served if since is None else served[served["received_at"] >= pd.Timestamp(since)]
    labelled = matured(prod, outcomes, as_of)
    if "label_available_at" not in labelled:
        labelled["label_available_at"] = pd.NaT
    known = labelled["label_available_at"]
    prod_train = labelled[known < holdout_start]
    recent = labelled[(known >= holdout_start) & (known <= as_of)]

    cols = [*FEATURES, "received_at", "breached"]
    # Up-weight production rows: ~3k drifted examples vs ~8k baseline rows otherwise barely move
    # the model. 4x was the only setting that reached a significant improvement in the M7
    # simulation (tuned on simulated data - re-tune on real traffic).
    train = pd.concat([base_train[cols].assign(sample_weight=1.0, source="original"),
                       prod_train[cols].assign(sample_weight=production_weight,
                                               source="production")],
                      ignore_index=True)
    train = train.sort_values("received_at").reset_index(drop=True)
    for c, cats in ((c, base_train[c].cat.categories) for c in FEATURES
                    if isinstance(base_train[c].dtype, pd.CategoricalDtype)):
        train[c] = pd.Categorical(train[c], categories=cats)
    stats = {
        "as_of": str(as_of), "holdout_start": str(holdout_start),
        "baseline_train_rows": len(base_train), "production_train_rows": len(prod_train),
        "production_train_suspect_rows": int(suspect_mask(prod_train).sum())
        if len(prod_train) else 0,
        "recent_holdout_rows": len(recent), "baseline_holdout_rows": len(base_holdout),
        "production_weight": production_weight,
        "unmatured_production_rows": int(len(prod) - len(labelled)),
    }
    return RetrainData(train, recent.reset_index(drop=True),
                       base_holdout.reset_index(drop=True), stats)
