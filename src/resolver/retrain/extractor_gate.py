"""Extractor promotion gate: champion vs challenger SLM on three fixed suites.

Written down *before* judging v3 (ADR-006). SLM v2 scored 96% on held-out drift but lost recall
on ROLLOVER long-tail phrasings it had seen in training; the aggregate hid it, the same way
aggregate calibration hid a broken slice in M6. A challenger is promoted only if ALL hold:

  1. held-out drift (reviewed notices neither model trained on, abstention rows excluded):
     reason accuracy >= champion + 0.10
  2. novel junk (hand-written, not from the abstention training templates): UNKNOWN >= 80%
  3. fresh baseline (a simulator run with an unseen seed, stratified per class): accuracy
     >= champion - 0.01
  4. fresh baseline: no class loses more than 0.05 recall (classes with n >= 30)
  5. parse failures <= 1% on every suite

Suites are scored per model with `resolver-retrain extractor-eval` (one served model at a time -
llama.cpp serves one GGUF) and compared with `resolver-retrain extractor-gate`.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from resolver.extract.base import Extractor
from resolver.extract.eval import run_extractor
from resolver.retrain.gate import GateResult

# Hand-written out-of-scope / unreadable messages. None follows an ABSTAIN_TEMPLATES pattern.
NOVEL_JUNK = [
    "Lunch order: 2x biryani, 1x raita. Pay at reception.",
    "Re: invoice dispute - please call me back when free",
    "Q3 headcount plan attached, comments by Friday",
    "S99123987 ### ### ###",
    "Meeting notes: discussed warehouse lighting upgrade",
    "ok",
    "Your parcel tracking number is 1Z999AA10123456784",
    "MSG|7781|??|??|END",
    "Can someone share the wifi password for the 3rd floor?",
    "Updated org chart, see attached PDF",
    "Congratulations to the ops team on a record quarter!",
    "Printer on level 2 is out of toner again",
    "<html><body>Unsubscribe</body></html>",
    "Out of office until Monday. For urgent matters contact the desk.",
    "????????",
    "Please approve my leave request for 3 days next week",
    "Fire drill at 11:00, assemble at the car park",
    "Quote request: 2 pallets, no ETA yet, will revert",
    "Test test 123",
    "New coffee machine installed in the break room",
]

SUITES = ("heldout", "baseline", "junk")


def fresh_baseline(notices: pd.DataFrame, per_class: int = 80, seed: int = 0) -> pd.DataFrame:
    """Stratified sample of baseline-tagged notices: up to `per_class` per reason code, so a
    rare class has enough rows for a per-class recall check."""
    base = notices[notices["drift_tag"] == "baseline"]
    parts = [g.sample(min(per_class, len(g)), random_state=seed)
             for _, g in base.groupby("gt_reason_code")]
    return pd.concat(parts).reset_index(drop=True)


def junk_notices() -> pd.DataFrame:
    return pd.DataFrame({
        "notice_id": [f"JUNK{i:03d}" for i in range(len(NOVEL_JUNK))], "text": NOVEL_JUNK,
        "drift_tag": "novel_junk", "gt_reason_code": "UNKNOWN", "gt_port": None,
        "gt_est_delay_hours": None, "gt_hold_code": None,
    })


def run_suites(extractor: Extractor, heldout: pd.DataFrame,
               baseline: pd.DataFrame) -> dict[str, pd.DataFrame]:
    return {"heldout": run_extractor(extractor, heldout),
            "baseline": run_extractor(extractor, baseline),
            "junk": run_extractor(extractor, junk_notices())}


def save(preds: dict[str, pd.DataFrame], out: str | Path) -> None:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name, df in preds.items():
        df.to_parquet(out / f"{name}.parquet", index=False)


def load(path: str | Path) -> dict[str, pd.DataFrame]:
    return {s: pd.read_parquet(Path(path) / f"{s}.parquet") for s in SUITES}


def _acc(df: pd.DataFrame) -> float:
    return float((df.gt_reason == df.pred_reason).mean()) if len(df) else float("nan")


def class_recall(df: pd.DataFrame, min_n: int = 30) -> dict[str, float]:
    return {c: _acc(g) for c, g in df.groupby("gt_reason") if len(g) >= min_n}


def summary(preds: dict[str, pd.DataFrame]) -> dict:
    drift = preds["heldout"][preds["heldout"].drift_tag != "abstain"]
    return {
        "heldout_drift_acc": _acc(drift),
        "heldout_abstain_unknown": float(
            (preds["heldout"].query("drift_tag == 'abstain'").pred_reason == "UNKNOWN").mean()),
        "novel_junk_unknown": float((preds["junk"].pred_reason == "UNKNOWN").mean()),
        "baseline_acc": _acc(preds["baseline"]),
        "baseline_class_recall": class_recall(preds["baseline"]),
        "max_parse_fail": float(max((~p.parse_ok).mean() for p in preds.values())),
    }


def evaluate(champion: dict[str, pd.DataFrame], challenger: dict[str, pd.DataFrame],
             min_drift_gain: float = 0.10, min_junk_unknown: float = 0.80,
             max_baseline_drop: float = 0.01, max_class_drop: float = 0.05,
             max_parse_fail: float = 0.01) -> GateResult:
    c, n = summary(champion), summary(challenger)
    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    check("heldout_drift_gain", n["heldout_drift_acc"] >= c["heldout_drift_acc"] + min_drift_gain,
          f"challenger {n['heldout_drift_acc']:.3f} vs champion {c['heldout_drift_acc']:.3f} "
          f"(need +{min_drift_gain:.2f})")
    check("novel_junk_abstains", n["novel_junk_unknown"] >= min_junk_unknown,
          f"UNKNOWN on {n['novel_junk_unknown']:.0%} of {len(NOVEL_JUNK)} unseen junk messages "
          f"(need {min_junk_unknown:.0%})")
    check("baseline_no_regression",
          n["baseline_acc"] >= c["baseline_acc"] - max_baseline_drop,
          f"challenger {n['baseline_acc']:.3f} vs champion {c['baseline_acc']:.3f} "
          f"(max drop {max_baseline_drop:.2f})")
    drops = {k: c["baseline_class_recall"][k] - v for k, v in n["baseline_class_recall"].items()
             if k in c["baseline_class_recall"]}
    worst = max(drops, key=drops.get) if drops else "n/a"
    check("no_class_recall_drop", not drops or drops[worst] <= max_class_drop,
          f"worst {worst}: {c['baseline_class_recall'].get(worst, float('nan')):.3f} -> "
          f"{n['baseline_class_recall'].get(worst, float('nan')):.3f}"
          f" (max drop {max_class_drop:.2f})")
    check("parse_failures", n["max_parse_fail"] <= max_parse_fail,
          f"{n['max_parse_fail']:.3f} (max {max_parse_fail:.2f})")
    return GateResult(all(x["pass"] for x in checks), checks, c, n)
