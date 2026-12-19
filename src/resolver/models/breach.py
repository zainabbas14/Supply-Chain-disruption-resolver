"""SLA-breach model: LightGBM + isotonic calibration, packaged as one versioned bundle.

Why calibrated probabilities matter here: the router thresholds on P(breach), the route optimizer
weighs penalties by it, and the M6 drift monitor compares predicted vs. observed breach rates
once labels mature. All three break if 0.7 doesn't mean ~70%.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression

from resolver.data.features import CATEGORIES, FEATURES, NUMERIC
from resolver.models.metrics import classification_metrics, reliability_table

PARAMS = dict(
    n_estimators=600,
    learning_rate=0.04,
    num_leaves=31,
    min_child_samples=40,
    subsample=0.8,
    subsample_freq=1,
    colsample_bytree=0.8,
    reg_lambda=1.0,
    verbose=-1,
)


@dataclass
class BreachModelBundle:
    model: lgb.LGBMClassifier
    calibrator: IsotonicRegression
    version: str
    trained_at: str
    data_fingerprint: str
    feature_spec: dict = field(default_factory=lambda: {"categories": CATEGORIES,
                                                         "numeric": NUMERIC})
    metrics: dict = field(default_factory=dict)

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        raw = self.model.predict_proba(X[FEATURES])[:, 1]
        return np.clip(self.calibrator.predict(raw), 0.0, 1.0)

    def save(self, out_dir: str | Path) -> Path:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        joblib.dump(self, out / "bundle.joblib")
        (out / "metadata.json").write_text(json.dumps({
            "version": self.version, "trained_at": self.trained_at,
            "data_fingerprint": self.data_fingerprint, "metrics": self.metrics,
        }, indent=2))
        return out / "bundle.joblib"

    @staticmethod
    def load(path: str | Path) -> BreachModelBundle:
        return joblib.load(path)


def fingerprint(df: pd.DataFrame) -> str:
    h = hashlib.sha256(pd.util.hash_pandas_object(df[FEATURES].astype(str), index=False).values)
    return h.hexdigest()[:12]


def temporal_split(df: pd.DataFrame, fracs=(0.7, 0.1, 0.1, 0.1)):
    """train / early-stop / calibration / test, ordered by notice time - never shuffled.

    With a `source` column (M7 retraining: original training set + production rows) each source
    is split over its own time range and the parts are concatenated. A single global time split
    would put every production row - they are the newest - into early-stop/calibration/test and
    none into training; up-weighting them then changes nothing (found in the M7 simulation)."""
    if "source" in df.columns and df["source"].nunique() > 1:
        per = [temporal_split(g.drop(columns="source"), fracs) for _, g in df.groupby("source")]
        return [pd.concat([p[i] for p in per]).sort_values("received_at").reset_index(drop=True)
                for i in range(len(fracs))]
    df = df.sort_values("received_at").reset_index(drop=True)
    cuts = [0, *np.cumsum([int(len(df) * f) for f in fracs[:-1]]).tolist(), len(df)]
    return [df.iloc[a:b] for a, b in zip(cuts[:-1], cuts[1:], strict=True)]


def train(df: pd.DataFrame, version: str | None = None, seed: int = 0) -> BreachModelBundle:
    """Optional `sample_weight` column: used by M7 to up-weight production rows so a few
    thousand drifted examples aren't drowned out by the original training set."""
    tr, es, cal, te = temporal_split(df)

    def w(part):
        return part["sample_weight"].to_numpy() if "sample_weight" in part else None

    model = lgb.LGBMClassifier(**PARAMS, random_state=seed)
    model.fit(
        tr[FEATURES], tr["breached"].astype(int), sample_weight=w(tr),
        eval_set=[(es[FEATURES], es["breached"].astype(int))],
        eval_sample_weight=None if w(es) is None else [w(es)],
        callbacks=[lgb.early_stopping(50, verbose=False)],
    )
    raw_cal = model.predict_proba(cal[FEATURES])[:, 1]
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    iso.fit(raw_cal, cal["breached"].astype(int), sample_weight=w(cal))

    now = datetime.now(UTC)
    bundle = BreachModelBundle(
        model=model, calibrator=iso,
        version=version or now.strftime("breach-%Y%m%d%H%M%S"),
        trained_at=now.isoformat(), data_fingerprint=fingerprint(df),
    )
    p_raw = model.predict_proba(te[FEATURES])[:, 1]
    p = bundle.predict_proba(te)
    y = te["breached"].astype(int).to_numpy()
    bundle.metrics = {
        "test": classification_metrics(y, p),
        "test_uncalibrated": classification_metrics(y, p_raw),
        "reliability": reliability_table(y, p),
        "sizes": {"train": len(tr), "early_stop": len(es), "calibration": len(cal),
                  "test": len(te)},
        "best_iteration": int(model.best_iteration_ or PARAMS["n_estimators"]),
    }
    return bundle


def evaluate(bundle: BreachModelBundle, df: pd.DataFrame) -> dict:
    y = df["breached"].astype(int).to_numpy()
    p = bundle.predict_proba(df)
    out = {"overall": classification_metrics(y, p)}
    if "drift_tag" in df:
        for tag, part in df.groupby("drift_tag"):
            out[str(tag)] = classification_metrics(
                part["breached"].astype(int).to_numpy(), bundle.predict_proba(part)
            )
    return out


def passes_gate(candidate: dict, champion: dict | None, max_auc_drop: float = 0.005,
                max_ece: float = 0.05) -> tuple[bool, list[str]]:
    """Promotion gate on *the same* holdout. Used by M7; defined here so it's unit-tested now."""
    reasons = []
    if candidate.get("ece", 1.0) > max_ece:
        reasons.append(f"ece {candidate['ece']:.3f} > {max_ece}")
    if champion is not None and candidate.get("roc_auc", 0) < champion.get("roc_auc", 0) \
            - max_auc_drop:
        reasons.append(f"auc {candidate['roc_auc']:.3f} < champion {champion['roc_auc']:.3f}")
    return (not reasons, reasons)
