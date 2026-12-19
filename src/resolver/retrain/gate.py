"""Promotion gate: champion vs challenger on the *same* holdouts.

A challenger is promoted only if ALL hold:
  1. recent holdout (outcomes learned most recently): Brier improves SIGNIFICANTLY - paired
     bootstrap 95% CI of (challenger - champion) per-row squared error entirely below 0 - and
     ECE <= max(0.05, champion's ECE). A plain "lower Brier" check flip-flopped between promote
     and reject on noise-sized differences (~0.002 on a few hundred rows) in the M7 simulation.
  2. baseline holdout: ROC-AUC drops by <= 0.01 and ECE <= 0.05 (no regression on the traffic
     the champion was good at)
  3. worst reason-code slice on the recent holdout: |gap| doesn't get worse by more than 0.02
  4. enough recent holdout rows to judge (otherwise: hold, don't guess)
Every criterion is reported, pass or fail, so a rejection says exactly why.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from resolver.models.breach import BreachModelBundle
from resolver.models.metrics import classification_metrics


def worst_slice_gap(df: pd.DataFrame, p: np.ndarray, by="reason_code", min_n=30):
    y = df["breached"].astype(int).to_numpy()
    worst, name = float(y.mean() - p.mean()) if len(y) else 0.0, "overall"
    for key, idx in df.groupby(by, observed=True).indices.items():
        if len(idx) < min_n:
            continue
        gap = float(y[idx].mean() - p[idx].mean())
        if abs(gap) > abs(worst):
            worst, name = gap, f"{by}={key}"
    return worst, name


@dataclass
class GateResult:
    promote: bool
    checks: list[dict] = field(default_factory=list)
    champion: dict = field(default_factory=dict)
    challenger: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def paired_bootstrap(y: np.ndarray, p_champion: np.ndarray, p_challenger: np.ndarray,
                     n_boot: int = 2000, seed: int = 0) -> tuple[float, float, float]:
    """Mean and 95% CI of the per-row Brier difference (challenger - champion). < 0 is better."""
    d = (p_challenger - y) ** 2 - (p_champion - y) ** 2
    rng = np.random.default_rng(seed)
    means = np.array([d[rng.integers(0, len(d), len(d))].mean() for _ in range(n_boot)])
    return float(d.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def _metrics(bundle: BreachModelBundle, df: pd.DataFrame) -> dict:
    if df.empty:
        return {}
    p = bundle.predict_proba(df)
    m = classification_metrics(df["breached"].astype(int).to_numpy(), p)
    m["worst_slice_gap"], m["worst_slice"] = worst_slice_gap(df, p)
    return m


def evaluate(champion: BreachModelBundle, challenger: BreachModelBundle,
             recent: pd.DataFrame, baseline: pd.DataFrame, min_recent: int = 100) -> GateResult:
    c_r, n_r = _metrics(champion, recent), _metrics(challenger, recent)
    c_b, n_b = _metrics(champion, baseline), _metrics(challenger, baseline)
    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    check("enough_recent_rows", len(recent) >= min_recent,
          f"{len(recent)} matured recent rows (need {min_recent})")
    if len(recent) >= min_recent:
        y = recent["breached"].astype(int).to_numpy()
        mean, lo, hi = paired_bootstrap(y, champion.predict_proba(recent),
                                        challenger.predict_proba(recent))
        check("recent_brier_improves_significantly", hi < 0,
              f"challenger {n_r['brier']:.4f} vs champion {c_r['brier']:.4f}; "
              f"diff {mean:+.4f}, 95% CI [{lo:+.4f}, {hi:+.4f}]")
        ece_cap = max(0.05, c_r["ece"])
        check("recent_ece", n_r["ece"] <= ece_cap,
              f"challenger {n_r['ece']:.4f} <= {ece_cap:.4f}")
        check("worst_slice_not_worse",
              abs(n_r["worst_slice_gap"]) <= abs(c_r["worst_slice_gap"]) + 0.02,
              f"challenger {n_r['worst_slice_gap']:+.3f} ({n_r['worst_slice']}) vs champion "
              f"{c_r['worst_slice_gap']:+.3f} ({c_r['worst_slice']})")
    check("baseline_auc_no_regression", n_b["roc_auc"] >= c_b["roc_auc"] - 0.01,
          f"challenger {n_b['roc_auc']:.4f} vs champion {c_b['roc_auc']:.4f}")
    check("baseline_ece", n_b["ece"] <= 0.05, f"challenger {n_b['ece']:.4f} <= 0.05")
    promote = all(c["pass"] for c in checks)
    return GateResult(promote, checks,
                      {"recent": c_r, "baseline": c_b, "version": champion.version},
                      {"recent": n_r, "baseline": n_b, "version": challenger.version})
