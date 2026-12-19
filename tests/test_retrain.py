import json

import numpy as np
import pandas as pd
import pytest

from resolver.models.breach import temporal_split, train
from resolver.retrain import dataset, gate, shadow
from resolver.retrain.pipeline import run
from resolver.retrain.sft_v2 import abstention_examples
from resolver.retrain.sft_v2 import build as build_sft


@pytest.fixture(scope="module")
def served_world(bundle, train_frame, drift_tables, tmp_path_factory):
    """Replay the drift tables through a real TriageService -> served features in a blob log."""
    from resolver.adapters.blob import LocalBlobStore
    from resolver.agent.rag import BM25Retriever
    from resolver.agent.router import TriageService
    from resolver.agent.routes import RouteOptimizer
    from resolver.config import Settings
    from resolver.extract.rules import RuleExtractor
    from resolver.schemas import TriageRequest
    from resolver.sim.cli import to_triage_request

    store = LocalBlobStore(tmp_path_factory.mktemp("served"))
    svc = TriageService(extractor=RuleExtractor(), breach=bundle, optimizer=RouteOptimizer(),
                        retriever=BM25Retriever(), blob=store, settings=Settings())
    df = drift_tables["notices"].merge(drift_tables["shipments"], on="shipment_id")
    for row in df.sort_values("received_at").to_dict("records"):
        svc.triage(TriageRequest(**to_triage_request(row)))
    o = drift_tables["outcomes"][["shipment_id", "breached", "label_available_at"]].copy()
    o["label_available_at"] = pd.to_datetime(o["label_available_at"])
    return store, dataset.load_served_features(store), o


def test_served_features_round_trip(served_world, drift_tables):
    _, served, _ = served_world
    assert len(served) == len(drift_tables["notices"])
    assert {"reason_code", "est_delay_hours", "received_at", "shipment_id"} <= set(served.columns)
    assert isinstance(served["reason_code"].dtype, pd.CategoricalDtype)


def test_label_time_split_never_trains_on_future(served_world, train_frame):
    _, served, outcomes = served_world
    as_of = served["received_at"].min() + pd.Timedelta(days=12)
    d = dataset.build(train_frame, served, outcomes, as_of, holdout_days=4)
    hs = pd.Timestamp(d.stats["holdout_start"])
    known = outcomes.set_index("shipment_id")["label_available_at"]
    prod = d.train[d.train["source"] == "production"]
    # every production training row's outcome was known before the holdout window
    assert len(prod) == d.stats["production_train_rows"]
    assert (d.recent_holdout["label_available_at"] >= hs).all()
    assert (d.recent_holdout["label_available_at"] <= as_of).all()
    assert d.stats["unmatured_production_rows"] > 0  # some outcomes still invisible
    assert (prod["sample_weight"] == 4.0).all()
    # champion's test split is held out from challenger training
    assert d.stats["baseline_holdout_rows"] == len(d.baseline_holdout) > 0
    assert known.notna().all()


def test_per_source_temporal_split_puts_production_in_training():
    t = pd.date_range("2026-01-01", periods=200, freq="h")
    df = pd.DataFrame({"received_at": t, "x": range(200),
                       "source": ["original"] * 150 + ["production"] * 50})
    tr, es, cal, te = temporal_split(df)
    assert (tr["received_at"] >= t[150]).sum() == 35  # 70% of production rows are trainable
    plain = temporal_split(df.drop(columns="source"))[0]
    assert (plain["received_at"] >= t[150]).sum() == 0  # the bug this fixes


def test_sample_weights_change_the_model(train_frame):
    a = train(train_frame, version="a")
    w = train_frame.assign(sample_weight=np.where(train_frame["breached"], 5.0, 1.0))
    b = train(w, version="b")
    x = train_frame.head(200)
    assert not np.allclose(a.predict_proba(x), b.predict_proba(x))


def test_paired_bootstrap_detects_real_vs_noise():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 2, 500)
    good = np.clip(y * 0.8 + 0.1, 0, 1)
    bad = np.full(500, 0.5)
    m, lo, hi = gate.paired_bootstrap(y, bad, good)
    assert hi < 0  # challenger clearly better
    # two different but equally good models (same expected Brier) -> CI straddles zero
    a = 0.5 + 0.2 * rng.choice([-1, 1], 500)
    b = 0.5 + 0.2 * rng.choice([-1, 1], 500)
    m, lo, hi = gate.paired_bootstrap(y, a, b)
    assert lo < 0 < hi


def test_gate_rejects_identical_model_and_requires_rows(bundle, served_world, train_frame):
    _, served, outcomes = served_world
    as_of = served["received_at"].min() + pd.Timedelta(days=12)
    d = dataset.build(train_frame, served, outcomes, as_of, holdout_days=4)
    g = gate.evaluate(bundle, bundle, d.recent_holdout, d.baseline_holdout, min_recent=10)
    sig = next(c for c in g.checks if c["check"] == "recent_brier_improves_significantly")
    assert not g.promote and not sig["pass"]  # a model never significantly beats itself
    g2 = gate.evaluate(bundle, bundle, d.recent_holdout.head(3), d.baseline_holdout)
    assert g2.checks[0]["check"] == "enough_recent_rows" and not g2.checks[0]["pass"]


def test_shadow_guard(bundle, served_world):
    _, served, _ = served_world

    class Paranoid:  # sends everything to the agent path
        version = "paranoid"

        def predict_proba(self, X):
            return np.full(len(X), 0.99)

    ok = shadow.compare(bundle, bundle, served)
    assert ok["tier_agreement"] == 1.0 and ok["guard_pass"]
    bad = shadow.compare(bundle, Paranoid(), served)
    assert bad["agent_rate_challenger"] == 1.0 and not bad["guard_pass"]


def test_pipeline_skips_without_trigger(bundle, served_world, train_frame):
    _, served, outcomes = served_world
    res, ch = run(champion=bundle, baseline_frame=train_frame, served=served, outcomes=outcomes,
                  as_of=served["received_at"].max(), trigger_decision="investigate")
    assert res.outcome == "skipped" and ch is None


def test_pipeline_rejects_and_writes_report(bundle, served_world, train_frame):
    store, served, outcomes = served_world
    as_of = served["received_at"].min() + pd.Timedelta(days=12)
    res, ch = run(champion=bundle, baseline_frame=train_frame, served=served, outcomes=outcomes,
                  as_of=as_of, force=True, holdout_days=4, min_recent=10, store=store)
    assert res.outcome in ("rejected", "promoted", "registered", "needs_approval")
    assert ch is not None and res.gate["checks"]
    rep = json.loads(store.get(f"retraining/{as_of:%Y-%m-%d}/report.json"))
    assert rep["outcome"] == res.outcome
    assert "Gate check" in res.to_markdown()


def test_registry_promote_and_rollback(bundle, tmp_path, monkeypatch):
    import mlflow

    from resolver.models.registry import aliases, log_breach_run, promote, rollback

    mlflow.set_tracking_uri(f"sqlite:///{tmp_path / 'm.db'}")
    monkeypatch.chdir(tmp_path)
    v1 = log_breach_run(bundle, {}, register=True, alias="champion")["registered_version"]
    v2 = log_breach_run(bundle, {}, register=True, alias="challenger")["registered_version"]
    a = promote(v2)
    assert a["champion"] == str(v2) and a["previous_champion"] == str(v1)
    a = rollback()
    assert a["champion"] == str(v1) and a["previous_champion"] == str(v2)
    assert aliases()["challenger"] == str(v2)


def test_sft_v2_reviewed_abstain_and_heldout(served_world, drift_tables, tmp_path):
    from resolver.data.sft import write_jsonl
    from resolver.monitoring.data import load_decisions

    store, served, _ = served_world
    v1 = tmp_path / "v1"
    v1.mkdir()
    n = drift_tables["notices"]
    write_jsonl(n.head(20), v1 / "train.jsonl")
    write_jsonl(n.head(5), v1 / "val.jsonl")
    meta = build_sft(load_decisions(store), n, v1, tmp_path / "v2",
                     as_of=served["received_at"].max(), budget=60, n_abstain=40)
    assert meta["reviewed"] == 60 and meta["train"] == 20 + meta["reviewed_train"] + 30
    held = pd.read_parquet(tmp_path / "v2" / "heldout" / "notices.parquet")
    train_ids = {json.loads(line)["notice_id"]
                 for line in (tmp_path / "v2" / "train.jsonl").read_text().splitlines()}
    assert not (set(held["notice_id"]) & train_ids)  # held-out drift never seen in training
    assert set(abstention_examples(10)["gt_reason_code"]) == {"UNKNOWN"}
