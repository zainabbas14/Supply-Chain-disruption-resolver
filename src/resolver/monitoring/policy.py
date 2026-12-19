"""Turn signals into one decision that M7 can act on.

  insufficient_data  too few decisions in the window (never silently "ok")
  ok              nothing moved
  investigate     one label-free signal moved - could be noise or a benign mix shift
  collect_labels  drift is real, but there aren't enough new labels to retrain on yet
  retrain         drift is real AND there are enough new labels *from the drifted traffic*
                  since the last training run

Two lessons from the M6 simulation (ADR-005):
- Retraining on drifted data without labels changes nothing, so 'drift' alone never means
  'retrain'.
- Counting *all* matured labels is wrong too: a week after a strike starts there were 817 new
  labels but only 6 of them were strike shipments (long voyages mature last). Only labels from
  *suspect* decisions (extractor UNKNOWN / shadow disagreement / low confidence) plus coordinator
  corrections can teach a retrained model anything about the new regime.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from resolver.monitoring import signals as S
from resolver.monitoring.data import matured

LABEL_FREE = ("extractor_drift", "low_confidence_rate", "text_mmd", "prediction_psi")


def suspect_mask(decisions: pd.DataFrame, conf_threshold: float = 0.9) -> pd.Series:
    """Decisions the extractor itself flags as possibly out-of-distribution."""
    m = (decisions["reason"] == "UNKNOWN") | (decisions["confidence"] < conf_threshold)
    if "shadow_disagrees" in decisions and decisions["shadow_disagrees"].notna().any():
        m |= decisions["shadow_disagrees"].fillna(False).astype(bool)
    return m


@dataclass
class DriftReport:
    window_start: str
    window_end: str
    as_of: str
    signals: list[S.Signal]
    new_labels: int
    decision: str
    reasons: list[str] = field(default_factory=list)
    matured_labels_all: int = 0

    def to_dict(self) -> dict:
        return {
            "window_start": self.window_start, "window_end": self.window_end,
            "as_of": self.as_of, "decision": self.decision, "reasons": self.reasons,
            "new_labels": self.new_labels, "matured_labels_all": self.matured_labels_all,
            "signals": [s.to_dict() for s in self.signals],
        }

    def to_markdown(self) -> str:
        lines = [
            f"## Drift report {self.window_start} → {self.window_end} (as of {self.as_of})",
            f"**Decision: `{self.decision}`** - " + "; ".join(self.reasons),
            "",
            "| Signal | Current | Reference | Status | n | Detail |",
            "|---|---|---|---|---|---|",
        ]
        for s in self.signals:
            detail = ", ".join(f"{k}={v}" for k, v in s.detail.items())
            lines.append(f"| {s.name} | {s.value} | {s.reference} | {s.status} | {s.n} | "
                         f"{detail} |")
        lines.append(f"\nNew labels from suspect traffic since last training: {self.new_labels} "
                     f"(all matured labels: {self.matured_labels_all})")
        return "\n".join(lines)


def decide(sigs: list[S.Signal], new_labels: int, min_labels: int = 200) -> tuple[str, list[str]]:
    by = {s.name: s for s in sigs}
    if by.get("extractor_drift") and by["extractor_drift"].status == "insufficient_data":
        return "insufficient_data", ["too few decisions in the window to judge"]
    lf_alerts = [n for n in LABEL_FREE if by.get(n) and by[n].status == "alert"]
    lf_moved = [n for n in LABEL_FREE if by.get(n) and by[n].status in ("warn", "alert")]
    cal = by.get("calibration")
    reasons = []
    drift = len(lf_alerts) >= 2 or (cal is not None and cal.status == "alert")
    if lf_alerts:
        reasons.append("label-free alerts: " + ", ".join(lf_alerts))
    if cal is not None and cal.status == "alert":
        reasons.append(f"calibration gap {cal.value} on {cal.n} matured labels")
    if drift:
        if new_labels >= min_labels:
            return "retrain", [*reasons, f"{new_labels} new labels >= {min_labels}"]
        return "collect_labels", [*reasons, f"only {new_labels} new labels (< {min_labels})"]
    if lf_moved:
        return "investigate", ["moved: " + ", ".join(lf_moved)]
    return "ok", ["no signal moved"]


def evaluate_window(
    decisions: pd.DataFrame,
    outcomes: pd.DataFrame,
    ref_start, ref_end, cur_start, cur_end, as_of,
    last_trained_at=None,
    feedback_count: int = 0,
    min_labels: int = 200,
    seed: int = 0,
    calib_start=None,
) -> DriftReport:
    """`calib_start` widens the calibration window backwards: a single day rarely has enough
    *matured* labels, so calibration looks at decisions since `calib_start` whose outcomes are
    known by `as_of`."""
    t = decisions["received_at"]
    ref = decisions[(t >= ref_start) & (t < ref_end)]
    cur = decisions[(t >= cur_start) & (t < cur_end)]
    as_of = pd.Timestamp(as_of)
    sigs = [
        S.extractor_drift(cur, ref),
        S.low_confidence_rate(cur, ref),
        S.text_mmd(ref["notice_text"].tolist(), cur["notice_text"].tolist(), seed=seed),
        S.prediction_psi(cur, ref),
        S.calibration(matured(
            decisions[(t >= (calib_start if calib_start is not None else cur_start))
                      & (t < cur_end)], outcomes, as_of)),
    ]
    since = pd.Timestamp(last_trained_at) if last_trained_at is not None else pd.Timestamp(ref_end)
    recent = decisions[(decisions["received_at"] >= since) & (t < cur_end)]
    m_all = matured(recent, outcomes, as_of)
    m_suspect = matured(recent[suspect_mask(recent)], outcomes, as_of)
    new_labels = int(len(m_suspect)) + int(feedback_count)
    decision, reasons = decide(sigs, new_labels, min_labels)
    fmt = "%Y-%m-%d %H:%M"
    return DriftReport(pd.Timestamp(cur_start).strftime(fmt), pd.Timestamp(cur_end).strftime(fmt),
                       as_of.strftime(fmt), sigs, new_labels, decision, reasons,
                       matured_labels_all=int(len(m_all)))
