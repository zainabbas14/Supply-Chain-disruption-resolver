import numpy as np

from resolver.data.features import CATEGORIES, FEATURES, feature_row, to_frame
from resolver.models.breach import BreachModelBundle, evaluate, passes_gate
from resolver.models.metrics import expected_calibration_error
from resolver.schemas import Extraction
from resolver.taxonomy import Reason


def test_feature_frame_handles_unseen_and_missing(baseline_tables):
    from resolver.schemas import Shipment

    s = baseline_tables["shipments"].iloc[0].to_dict()
    s["via"] = None
    row = feature_row(Shipment(**s), Extraction(reason_code=Reason.LABOR_STRIKE,
                                                hold_code="CH7"), 10.0)
    df = to_frame([row, {**row, "carrier": "Brand New Carrier"}])
    assert list(df.columns) == FEATURES
    assert df.reason_code.iloc[0] == "LABOR_STRIKE"
    assert df.carrier.isna().iloc[1]  # unknown category -> missing, not a crash
    assert list(df.reason_code.cat.categories) == CATEGORIES["reason_code"]
    assert np.isnan(df.est_delay_hours.iloc[0])


def test_model_quality_and_calibration(bundle):
    m = bundle.metrics["test"]
    assert m["roc_auc"] > 0.85
    assert m["ece"] < 0.06


def test_drift_breaks_calibration(bundle, drift_tables):
    from resolver.data.features import build_training_frame
    from resolver.extract.rules import RuleExtractor

    ev = evaluate(bundle, build_training_frame(drift_tables, RuleExtractor()))
    strike = ev["port_strike"]
    assert strike["mean_pred"] < strike["base_rate"] - 0.15  # model underestimates strike risk
    assert strike["ece"] > ev["baseline"]["ece"] * 2


def test_bundle_roundtrip(bundle, train_frame, tmp_path):
    path = bundle.save(tmp_path / "m")
    loaded = BreachModelBundle.load(path)
    x = train_frame.head(20)
    np.testing.assert_allclose(loaded.predict_proba(x), bundle.predict_proba(x))
    assert (tmp_path / "m" / "metadata.json").exists()


def test_ece_perfect_and_bad():
    y = np.array([0, 1] * 50)
    assert expected_calibration_error(y, np.full(100, 0.5)) < 1e-9
    assert expected_calibration_error(y, np.full(100, 0.9)) > 0.3


def test_promotion_gate():
    champ = {"roc_auc": 0.90, "ece": 0.02}
    assert passes_gate({"roc_auc": 0.91, "ece": 0.03}, champ)[0]
    ok, why = passes_gate({"roc_auc": 0.80, "ece": 0.09}, champ)
    assert not ok and len(why) == 2


def test_mlflow_register_and_load(bundle, tmp_path, monkeypatch):
    import mlflow

    from resolver.models.registry import BREACH_MODEL_NAME, log_breach_run
    from resolver.serving.factory import load_breach_model

    mlflow.set_tracking_uri(f"sqlite:///{tmp_path / 'mlflow.db'}")
    monkeypatch.chdir(tmp_path)  # artifacts land in tmp
    res = log_breach_run(bundle, {"lr": 0.04}, register=True, alias="champion")
    assert res["alias"] == "champion"
    loaded = load_breach_model(f"models:/{BREACH_MODEL_NAME}@champion")
    assert loaded.version == bundle.version


def test_load_model_from_blob_uri(bundle, tmp_path):
    """blob://<container>/<path> - the URI the Container App uses in Azure (M4)."""
    import pytest

    from resolver.adapters.blob import LocalBlobStore
    from resolver.config import Settings
    from resolver.serving.factory import load_breach_model

    src = bundle.save(tmp_path / "out")
    LocalBlobStore(tmp_path / "blob").put("models/breach_model/bundle.joblib", src.read_bytes())
    s = Settings(blob_backend="local", blob_local_root=str(tmp_path / "blob"))
    loaded = load_breach_model("blob://models/breach_model/bundle.joblib", s)
    assert loaded.version == bundle.version
    with pytest.raises(ValueError):
        load_breach_model("blob://models", s)
