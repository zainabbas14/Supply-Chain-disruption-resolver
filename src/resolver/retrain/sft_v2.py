"""Extractor SFT v2: the fast lever after drift.

1. Coordinator review of *suspect* production notices (UNKNOWN / shadow disagreement / low
   confidence) - here SIMULATED with the simulator's ground truth, under a review budget. In
   production these come from /v1/feedback corrections.
2. Abstention examples labelled UNKNOWN - out-of-scope or unreadable text - so the SLM can say
   "I don't know" (M2.1 found it never does; that broke the UNKNOWN-rate drift signal).
3. Optional (v3): class-balanced long-tail augmentation (`retrain.longtail`) - v2 lost recall
   on rare baseline phrasings it had seen only ~1% of the time.
4. v2 = v1 train + reviewed (time-split) + abstention [+ long-tail]. The held-out reviewed
   notices are written as a notices table, so `resolver-retrain extractor-eval` can compare
   models on drift none of them has seen in training.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from resolver.data.sft import to_example
from resolver.monitoring.policy import suspect_mask

ABSTAIN_TEMPLATES = [
    "Please find attached the monthly statement for account {n}. Kind regards, Billing.",
    "Reminder: team sync moved to {h}:00 tomorrow.",
    "Your password will expire in {d} days. Click here to reset.",
    "STS|{sid}|LOC=XXXXX|RSN=ZQ{n}|ETA+?",
    "{sid} -- see previous message --",
    "FW: FW: RE: {sid}",
    "Automated test message {n}, please ignore.",
    "Thank you for your order #{n}. It will be processed shortly.",
    "{sid} EXC ?? @ ?? DLY ??",
    "Holiday schedule: office closed on day {d}.",
]


def abstention_examples(n: int, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        tpl = ABSTAIN_TEMPLATES[i % len(ABSTAIN_TEMPLATES)]
        text = tpl.format(n=int(rng.integers(1000, 99999)), h=int(rng.integers(8, 18)),
                          d=int(rng.integers(1, 30)), sid=f"S99{int(rng.integers(1e6, 9e6))}")
        rows.append({"notice_id": f"ABS{i:05d}", "text": text, "drift_tag": "abstain",
                     "gt_reason_code": "UNKNOWN", "gt_port": None, "gt_est_delay_hours": None,
                     "gt_hold_code": None, "received_at": pd.Timestamp("2026-01-01")})
    return pd.DataFrame(rows)


def select_for_review(decisions: pd.DataFrame, budget: int, as_of, seed: int = 0):
    """Coordinators review suspect decisions received before as_of, newest first is too narrow
    (one regime); sample uniformly across the suspect pool instead."""
    pool = decisions[(decisions["received_at"] < pd.Timestamp(as_of)) & suspect_mask(decisions)]
    if len(pool) > budget:
        pool = pool.sample(budget, random_state=seed)
    return pool.sort_values("received_at")


def build(decisions: pd.DataFrame, ground_truth: pd.DataFrame, v1_dir: str | Path,
          out_dir: str | Path, as_of, budget: int = 300, n_abstain: int = 200,
          test_frac: float = 0.25, seed: int = 0, longtail_per_class: int = 0) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    reviewed = select_for_review(decisions, budget, as_of, seed)
    gt = ground_truth.set_index("notice_id")
    rev = gt.loc[gt.index.intersection(reviewed["notice_id"])].reset_index()
    rev = rev.sort_values("received_at")
    cut = int(len(rev) * (1 - test_frac))
    rev_train, rev_test = rev.iloc[:cut], rev.iloc[cut:]
    abst = abstention_examples(n_abstain, seed)
    a_cut = int(len(abst) * (1 - test_frac))

    def write(name: str, frames: list[pd.DataFrame], extra_lines: list[str] | None = None) -> int:
        n = 0
        with (out / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            for line in extra_lines or []:
                f.write(line)
                n += 1
            for df in frames:
                for row in df.to_dict("records"):
                    f.write(json.dumps(to_example(row)) + "\n")
                    n += 1
        return n

    extra = []
    if longtail_per_class:
        from resolver.retrain.longtail import longtail_examples

        extra = [longtail_examples(longtail_per_class, seed=seed + 1)]
    v1 = Path(v1_dir)
    counts = {
        "train": write("train", [rev_train, abst.iloc[:a_cut], *extra],
                       (v1 / "train.jsonl").read_text(encoding="utf-8").splitlines(True)),
        "val": write("val", [], (v1 / "val.jsonl").read_text(encoding="utf-8").splitlines(True)),
        "test_drift": write("test_drift", [rev_test, abst.iloc[a_cut:]]),
    }
    heldout = out / "heldout"
    heldout.mkdir(exist_ok=True)
    pd.concat([rev_test, abst.iloc[a_cut:]]).to_parquet(heldout / "notices.parquet", index=False)
    meta = {
        "as_of": str(pd.Timestamp(as_of)), "review_budget": budget,
        "reviewed": len(rev), "reviewed_by_tag": rev["drift_tag"].value_counts().to_dict(),
        "reviewed_train": len(rev_train), "reviewed_heldout": len(rev_test),
        "abstain_train": a_cut, "abstain_heldout": len(abst) - a_cut,
        "longtail_train": int(sum(len(e) for e in extra)), **counts,
        "note": "coordinator review simulated with simulator ground truth",
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2, default=str))
    return meta
