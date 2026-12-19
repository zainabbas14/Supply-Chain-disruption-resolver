import json

import numpy as np
import pandas as pd
import pytest

from resolver.monitoring import signals as S
from resolver.monitoring.data import load_decisions, matured
from resolver.monitoring.policy import decide, evaluate_window, suspect_mask

BASE_TEXTS = [
    "Port congestion at Rotterdam (NLRTM): berthing for S07{:06d} delayed by 30 hours.",
    "Typhoon warning at SGSIN. Shipment S07{:06d} expected to be held about 12 hours.",
    "Status update for S07{:06d}: in transit, no exceptions reported at CNSHA.",
]
DRIFT_TEXTS = [
    "STS|S11{:06d}|LOC=NLRTM|RSN=LBR|ETA+96H",
    "Walkout by stevedores at NLRTM. All moves suspended; S11{:06d} likely delayed 4 days.",
]


def _decisions(n, start, unknown_rate=0.1, texts=BASE_TEXTS, p_mean=0.3, seed=0, shadow=None):
    rng = np.random.default_rng(seed)
    unk = rng.random(n) < unknown_rate
    return pd.DataFrame({
        "request_id": [f"r{seed}-{i}" for i in range(n)],
        "received_at": pd.Timestamp(start) + pd.to_timedelta(rng.uniform(0, 24, n), unit="h"),
        "notice_id": [f"n{seed}-{i}" for i in range(n)],
        "shipment_id": [f"s{seed}-{i}" for i in range(n)],
        "notice_text": [texts[i % len(texts)].format(i) for i in range(n)],
        "reason": np.where(unk, "UNKNOWN", "WEATHER"),
        "confidence": np.where(unk, 0.1, 0.95),
        "backend": "rules", "parse_ok": True,
        "shadow_reason": None,
        "shadow_disagrees": shadow if shadow is not None else None,
        "breach_probability": np.clip(rng.normal(p_mean, 0.1, n), 0, 1),
        "breach_model_version": "m", "risk_tier": "low", "route": "log_only",
        "cargo_value_usd": 1000.0,
    })


# --- signals ----------------------------------------------------------------------------------
def test_extractor_drift_unknown_rate_alerts():
    ref = _decisions(200, "2026-11-01", unknown_rate=0.1, seed=1)
    cur = _decisions(200, "2026-11-08", unknown_rate=0.45, seed=2)
    s = S.extractor_drift(cur, ref)
    assert s.detail["metric"] == "unknown_rate" and s.status == "alert"
    assert S.extractor_drift(_decisions(200, "2026-11-08", seed=3), ref).status == "ok"


def test_extractor_drift_prefers_shadow_disagreement():
    ref = _decisions(200, "2026-11-01", seed=1, shadow=[False] * 182 + [True] * 18)
    cur = _decisions(200, "2026-11-08", seed=2, shadow=[True] * 140 + [False] * 60)
    s = S.extractor_drift(cur, ref)
    assert s.detail["metric"] == "shadow_disagreement_rate"
    assert s.value == 0.7 and s.reference == 0.09 and s.status == "alert"


def test_text_mmd_flags_new_vocabulary_not_id_churn():
    ref = [t.format(i) for i in range(150) for t in BASE_TEXTS][:300]
    same = [t.format(i + 50_000) for i in range(150) for t in BASE_TEXTS][:300]  # new IDs only
    drift = ref[:150] + [t.format(i) for i in range(75) for t in DRIFT_TEXTS]
    assert S.text_mmd(ref, same, n_perm=100).status == "ok"  # digits are masked
    shifted = S.text_mmd(ref, drift, n_perm=100)
    assert shifted.status == "alert" and shifted.detail["p_value"] < 0.01


def test_psi_bands():
    rng = np.random.default_rng(0)
    a = rng.beta(2, 5, 2000)
    assert S.psi(a, rng.beta(2, 5, 2000)) < 0.1
    assert S.psi(a, rng.beta(5, 2, 2000)) > 0.25


def test_calibration_finds_worst_slice():
    df = pd.DataFrame({
        "reason": ["WEATHER"] * 200 + ["UNKNOWN"] * 60,
        "breach_probability": [0.3] * 200 + [0.3] * 60,
        "breached": [True] * 60 + [False] * 140 + [True] * 50 + [False] * 10,
    })
    s = S.calibration(df)
    assert s.detail["worst_slice"] == "reason=UNKNOWN"
    assert s.value == pytest.approx(50 / 60 - 0.3, abs=1e-3) and s.status == "alert"
    assert S.calibration(df.head(20)).status == "insufficient_data"


# --- label maturity ---------------------------------------------------------------------------
def test_matured_never_sees_future_labels():
    dec = pd.DataFrame({"shipment_id": ["a", "b", "c"], "x": [1, 2, 3]})
    out = pd.DataFrame({"shipment_id": ["a", "b", "c"], "breached": [True, False, True],
                        "label_available_at": pd.to_datetime(["2026-11-01", "2026-11-05",
                                                              "2026-12-01"])})
    assert set(matured(dec, out, pd.Timestamp("2026-11-06"))["shipment_id"]) == {"a", "b"}
    assert matured(dec, out, pd.Timestamp("2026-10-01")).empty


def test_suspect_mask():
    d = pd.DataFrame({"reason": ["UNKNOWN", "WEATHER", "WEATHER", "WEATHER"],
                      "confidence": [0.1, 0.95, 0.5, 0.99],
                      "shadow_disagrees": [None, False, False, True]})
    assert suspect_mask(d).tolist() == [True, False, True, True]


# --- policy -----------------------------------------------------------------------------------
def _sig(name, status):
    return S.Signal(name, 0.0, 0.0, status, 100)


@pytest.mark.parametrize("statuses,labels,expected", [
    ({"extractor_drift": "ok", "text_mmd": "ok"}, 0, "ok"),
    ({"extractor_drift": "warn", "text_mmd": "ok"}, 0, "investigate"),
    ({"extractor_drift": "alert", "text_mmd": "ok"}, 999, "investigate"),  # one signal != drift
    ({"extractor_drift": "alert", "text_mmd": "alert"}, 50, "collect_labels"),
    ({"extractor_drift": "alert", "text_mmd": "alert"}, 250, "retrain"),
    ({"extractor_drift": "insufficient_data", "text_mmd": "ok"}, 999, "insufficient_data"),
])
def test_decide(statuses, labels, expected):
    sigs = [_sig(n, s) for n, s in statuses.items()]
    assert decide(sigs, labels, min_labels=200)[0] == expected


def test_calibration_alert_alone_counts_as_drift():
    sigs = [_sig("extractor_drift", "ok"), _sig("calibration", "alert")]
    assert decide(sigs, 10)[0] == "collect_labels"


def test_evaluate_window_end_to_end():
    ref = _decisions(200, "2026-11-01", unknown_rate=0.1, seed=1)
    cur = _decisions(200, "2026-11-08", unknown_rate=0.5, texts=DRIFT_TEXTS, p_mean=0.6, seed=2)
    dec = pd.concat([ref, cur], ignore_index=True)
    out = pd.DataFrame({"shipment_id": dec["shipment_id"], "breached": True,
                        "label_available_at": dec["received_at"] + pd.Timedelta(hours=1)})
    rep = evaluate_window(dec, out, "2026-11-01", "2026-11-02", "2026-11-08", "2026-11-09",
                          as_of="2026-11-09", min_labels=50)
    assert rep.decision == "retrain"
    # only suspect traffic whose outcome is already known at as_of counts
    known = out.set_index("shipment_id")["label_available_at"] <= pd.Timestamp("2026-11-09")
    expected = cur[suspect_mask(cur)]["shipment_id"].map(known).sum()
    assert rep.new_labels == expected < int(suspect_mask(cur).sum())
    assert rep.matured_labels_all >= rep.new_labels
    md = rep.to_markdown()
    assert "retrain" in md and "| text_mmd |" in md
    json.dumps(rep.to_dict())  # serialisable for blob storage


def test_load_decisions_from_router_logs(service, drift_tables):
    from tests.conftest import make_request

    for tag in ("baseline", "port_strike"):
        service.triage(make_request(drift_tables, lambda d, t=tag: d.drift_tag == t))
    df = load_decisions(service.blob)
    assert len(df) == 2
    assert df["received_at"].notna().all() and df["reason"].notna().all()
    assert "UNKNOWN" in set(df["reason"])  # strike notice is unreadable to the rules
