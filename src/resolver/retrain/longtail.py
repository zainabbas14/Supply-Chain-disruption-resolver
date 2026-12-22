"""Class-balanced long-tail augmentation for extractor SFT (v3).

Why: in the simulator, long-tail phrasings are 15% of baseline notices, spread over 8 classes and
2-3 templates each, so a rare one (e.g. ROLLOVER "shut out of the ... sailing") is ~1% of the
training data. SLM v2 lost recall on exactly those (ROLLOVER read as PORT_CONGESTION) although
v1 got them right. A fix tuned to the observed errors would be grading on the test set, so this
adds the same number of fresh examples for *every* class, spread evenly over *every* long-tail
template - not just the ones v2 got wrong.

Rendering mirrors `sim.generator` (delay wording, footers, typos, upper-casing) with its own rng
and an `S98` shipment-id prefix, so no row can coincide with a simulated or abstention notice.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from resolver.sim import templates as T
from resolver.sim.generator import Simulator, _fmt_delay
from resolver.taxonomy import CARRIERS, HOLD_CODES, PORTS, Reason


def longtail_examples(per_class: int = 30, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    typo = Simulator(seed=seed)  # only its _typo helper (uses its own rng)
    carriers, ports, holds = list(CARRIERS), list(PORTS), list(HOLD_CODES)
    rows = []
    for reason, templates in T.LONG_TAIL.items():
        for k in range(per_class):
            tpl = templates[k % len(templates)]  # round-robin: every template equally often
            port = str(rng.choice(ports))
            hold = str(rng.choice(holds)) if reason is Reason.CUSTOMS_HOLD else None
            delay_txt, est = ("", None)
            if reason is not Reason.NONE:
                delay_txt, est = _fmt_delay(rng, float(rng.uniform(3, 200)))
            sid = f"S98{int(rng.integers(1_000_000, 9_999_999))}"
            text = tpl.format(carrier=str(rng.choice(carriers)), sid=sid, port=port,
                              port_name=PORTS[port], delay=delay_txt, hold=hold or "",
                              hold_desc=HOLD_CODES.get(hold or "", ""))
            text += str(rng.choice(T.FOOTERS)).format(ticket=int(rng.integers(10_000, 99_999)))
            if rng.random() < 0.08:
                text = typo._typo(text)
            if rng.random() < 0.05:
                text = text.upper()
            rows.append({
                "notice_id": f"LT{len(rows):05d}", "text": text, "drift_tag": "baseline",
                "gt_reason_code": reason.value,
                "gt_port": port if reason is not Reason.NONE else None,
                "gt_est_delay_hours": None if est is None else round(est, 1),
                "gt_hold_code": hold, "received_at": pd.Timestamp("2026-01-01"),
            })
    return pd.DataFrame(rows)
