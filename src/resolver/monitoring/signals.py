"""Drift signals. Each compares a *current* window of production decisions with a *reference*
window and returns a Signal with a status (ok | warn | alert).

Label-free (available immediately):
  extractor_drift      SLM vs shadow-rules disagreement rate; UNKNOWN rate if rules are primary
  low_confidence_rate  share of extractions with reason-token confidence < 0.9
  text_mmd             MMD between notice-text distributions, permutation-test p-value
  prediction_psi       PSI of predicted breach probabilities

Label-based (only once outcomes mature, days later):
  calibration          predicted vs observed breach rate + ECE on matured decisions

Measured basis for the label-free thresholds (M2.1 eval, held-out, SLM primary): disagreement
9% baseline vs 68-100% on drift slices; reason-token confidence 1.00 baseline vs 0.65 on strikes.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import HashingVectorizer

from resolver.models.metrics import expected_calibration_error


@dataclass
class Signal:
    name: str
    value: float | None
    reference: float | None
    status: str  # ok | warn | alert | insufficient_data
    n: int
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _status(delta: float, warn: float, alert: float) -> str:
    if delta >= alert:
        return "alert"
    if delta >= warn:
        return "warn"
    return "ok"


# --- label-free -------------------------------------------------------------------------------
def extractor_drift(cur: pd.DataFrame, ref: pd.DataFrame, warn=0.07, alert=0.15,
                    min_n=30) -> Signal:
    """Rate of 'the extractor can't read this'. With an SLM primary that is disagreement with the
    shadow rules (the SLM itself never abstains); with rules primary it is the UNKNOWN rate."""
    shadow = cur["shadow_disagrees"].notna().any() and ref["shadow_disagrees"].notna().any()
    if shadow:
        metric = "shadow_disagreement_rate"

        def rate(d):
            return float(d["shadow_disagrees"].dropna().astype(bool).mean())
    else:
        metric = "unknown_rate"

        def rate(d):
            return float((d["reason"] == "UNKNOWN").mean())

    if len(cur) < min_n or len(ref) < min_n:
        return Signal("extractor_drift", None, None, "insufficient_data", len(cur),
                      {"metric": metric})
    c, r = rate(cur), rate(ref)
    return Signal("extractor_drift", round(c, 4), round(r, 4), _status(c - r, warn, alert),
                  len(cur), {"metric": metric, "delta": round(c - r, 4)})


def low_confidence_rate(cur: pd.DataFrame, ref: pd.DataFrame, threshold=0.9, warn=0.07,
                        alert=0.15, min_n=30) -> Signal:
    if len(cur) < min_n or len(ref) < min_n:
        return Signal("low_confidence_rate", None, None, "insufficient_data", len(cur))
    c = float((cur["confidence"] < threshold).mean())
    r = float((ref["confidence"] < threshold).mean())
    return Signal("low_confidence_rate", round(c, 4), round(r, 4), _status(c - r, warn, alert),
                  len(cur), {"threshold": threshold, "delta": round(c - r, 4)})


_DIGITS = re.compile(r"\d")


def normalize_text(t: str) -> str:
    """Mask digits before comparing distributions. Shipment IDs, ticket numbers and dates change
    every day; without masking, MMD flags ID churn as drift (seen in the M6 simulation: p=0.005
    on days with zero drifted notices, because drift-period IDs start with a different prefix)."""
    return _DIGITS.sub("0", t.lower())


_VEC = HashingVectorizer(analyzer="char_wb", ngram_range=(3, 5), n_features=2**12,
                         alternate_sign=False, norm="l2")


def _mmd2(K: np.ndarray, n: int) -> float:
    kxx, kyy, kxy = K[:n, :n], K[n:, n:], K[:n, n:]
    m = K.shape[0] - n
    return float((kxx.sum() - np.trace(kxx)) / (n * (n - 1))
                 + (kyy.sum() - np.trace(kyy)) / (m * (m - 1)) - 2 * kxy.mean())


def text_mmd(ref_texts: list[str], cur_texts: list[str], max_n=300, n_perm=200, seed=0,
             warn_p=0.05, alert_p=0.01, min_n=30) -> Signal:
    """Kernel two-sample test (unbiased MMD^2, RBF kernel, median-heuristic bandwidth) on
    character n-gram features of notice text. Catches new vocabulary and formats (strike
    wording, terse EDI codes) without any labels. Features are hashed n-grams - $0 and
    dependency-free; a sentence-embedding model is a drop-in upgrade."""
    if len(ref_texts) < min_n or len(cur_texts) < min_n:
        return Signal("text_mmd", None, None, "insufficient_data", len(cur_texts))
    rng = np.random.default_rng(seed)
    a = list(rng.choice(ref_texts, min(max_n, len(ref_texts)), replace=False))
    b = list(rng.choice(cur_texts, min(max_n, len(cur_texts)), replace=False))
    X = _VEC.transform([normalize_text(t) for t in a + b]).toarray()
    sq = (X * X).sum(1)
    D = np.maximum(sq[:, None] + sq[None, :] - 2 * X @ X.T, 0.0)
    bw = np.median(D[np.triu_indices_from(D, 1)]) or 1.0
    K = np.exp(-D / bw)
    n = len(a)
    stat = _mmd2(K, n)
    null = np.empty(n_perm)
    for i in range(n_perm):
        p = rng.permutation(K.shape[0])
        null[i] = _mmd2(K[np.ix_(p, p)], n)
    p_value = float((1 + (null >= stat).sum()) / (1 + n_perm))
    status = "alert" if p_value < alert_p else "warn" if p_value < warn_p else "ok"
    return Signal("text_mmd", round(stat, 5), round(float(np.median(null)), 5), status, len(b),
                  {"p_value": round(p_value, 4), "n_ref": len(a), "n_perm": n_perm})


def psi(ref: np.ndarray, cur: np.ndarray, bins: int = 10) -> float:
    """Population Stability Index with reference-quantile bins."""
    ref, cur = np.asarray(ref, float), np.asarray(cur, float)
    edges = np.unique(np.quantile(ref, np.linspace(0, 1, bins + 1)))
    if len(edges) < 3:
        edges = np.linspace(0, 1, bins + 1)
    edges[0], edges[-1] = -np.inf, np.inf
    r = np.histogram(ref, edges)[0] / len(ref)
    c = np.histogram(cur, edges)[0] / len(cur)
    r, c = np.clip(r, 1e-4, None), np.clip(c, 1e-4, None)
    return float(((c - r) * np.log(c / r)).sum())


def prediction_psi(cur: pd.DataFrame, ref: pd.DataFrame, warn=0.1, alert=0.25,
                   min_n=30) -> Signal:
    """Rule-of-thumb PSI bands: <0.1 stable, 0.1-0.25 moderate shift, >0.25 major shift."""
    if len(cur) < min_n or len(ref) < min_n:
        return Signal("prediction_psi", None, None, "insufficient_data", len(cur))
    v = psi(ref["breach_probability"], cur["breach_probability"])
    return Signal("prediction_psi", round(v, 4), 0.0, _status(v, warn, alert), len(cur),
                  {"mean_pred_cur": round(float(cur["breach_probability"].mean()), 4),
                   "mean_pred_ref": round(float(ref["breach_probability"].mean()), 4)})


# --- label-based ------------------------------------------------------------------------------
def calibration(matured_cur: pd.DataFrame, warn=0.05, alert=0.10, min_n=50, by="reason",
                min_slice=30) -> Signal:
    """Only decisions whose outcome is already known. A gap between predicted and observed breach
    rate is the one signal that says the *breach model* is wrong, not just that inputs moved.

    Checked per slice (default: the extracted reason code, which production can see), because
    the aggregate hides it: in the M6 simulation the overall gap stayed within +/-0.04 while the
    UNKNOWN slice - where the strike notices land - was badly under-predicted. The signal value is
    the worst slice gap (observed - predicted)."""
    n = len(matured_cur)
    if n < min_n:
        return Signal("calibration", None, None, "insufficient_data", n,
                      {"min_n": min_n, "note": "labels not matured yet"})
    y = matured_cur["breached"].astype(int).to_numpy()
    p = matured_cur["breach_probability"].astype(float).to_numpy()
    overall_gap = float(y.mean() - p.mean())
    ece = expected_calibration_error(y, p)
    worst_name, worst_gap, worst_n = "overall", overall_gap, n
    for key, g in matured_cur.groupby(by):
        if len(g) < min_slice:
            continue
        gap = float(g["breached"].astype(int).mean() - g["breach_probability"].mean())
        if abs(gap) > abs(worst_gap):
            worst_name, worst_gap, worst_n = str(key), gap, len(g)
    status = _status(max(abs(worst_gap), ece), warn, alert)
    return Signal("calibration", round(worst_gap, 4), 0.0, status, n,
                  {"worst_slice": f"{by}={worst_name}", "slice_n": worst_n,
                   "overall_gap": round(overall_gap, 4), "ece": round(ece, 4)})
