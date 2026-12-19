"""MLflow tracking + registry helpers. Locally the backend is sqlite (`sqlite:///mlflow.db`);
in M4 the same code points at the AML workspace's MLflow URI - no code change."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
os.environ.setdefault("DO_NOT_TRACK", "true")

BREACH_MODEL_NAME = "breach-model"


def _flatten(d: dict, prefix: str = "") -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        elif isinstance(v, int | float) and not isinstance(v, bool):
            out[key.replace(" ", "_")] = float(v)
    return out


def log_breach_run(bundle, params: dict[str, Any], extra_metrics: dict | None = None,
                   register: bool = False, alias: str | None = None) -> dict:
    import mlflow
    import mlflow.pyfunc

    class BreachPyfunc(mlflow.pyfunc.PythonModel):
        def load_context(self, context):
            from resolver.models.breach import BreachModelBundle

            self.bundle = BreachModelBundle.load(context.artifacts["bundle"])

        def predict(self, context, model_input, params=None):
            from resolver.data.features import to_frame

            return self.bundle.predict_proba(to_frame(model_input.to_dict("records")))

    mlflow.set_experiment("breach-model")
    with mlflow.start_run(run_name=bundle.version) as run, tempfile.TemporaryDirectory() as tmp:
        mlflow.log_params(params)
        mlflow.set_tags({"model_version": bundle.version,
                         "data_fingerprint": bundle.data_fingerprint})
        metrics = {k: v for k, v in bundle.metrics.items() if k != "reliability"}
        mlflow.log_metrics(_flatten(metrics))
        if extra_metrics:
            mlflow.log_metrics(_flatten(extra_metrics, "eval."))
        path = bundle.save(Path(tmp) / "bundle")
        rel = Path(tmp) / "reliability.json"
        rel.write_text(json.dumps(bundle.metrics.get("reliability", []), indent=2))
        mlflow.log_artifact(str(rel))
        info = mlflow.pyfunc.log_model(
            name="breach", python_model=BreachPyfunc(), artifacts={"bundle": str(path)},
            registered_model_name=BREACH_MODEL_NAME if register else None,
        )
        result = {"run_id": run.info.run_id, "model_uri": info.model_uri}
    if register and alias:
        from mlflow import MlflowClient

        client = MlflowClient()
        latest = max(client.search_model_versions(f"name='{BREACH_MODEL_NAME}'"),
                     key=lambda v: int(v.version))
        client.set_registered_model_alias(BREACH_MODEL_NAME, alias, latest.version)
        result |= {"registered_version": latest.version, "alias": alias}
    return result


def log_extractor_eval(backend: str, model_version: str, metrics: dict) -> str:
    import mlflow

    mlflow.set_experiment("extractor-eval")
    with mlflow.start_run(run_name=f"{backend}:{model_version}") as run:
        mlflow.set_tags({"backend": backend, "model_version": model_version})
        mlflow.log_metrics(_flatten(metrics))
        return run.info.run_id


# --- M7: champion / challenger lifecycle --------------------------------------------------------
def aliases(name: str = BREACH_MODEL_NAME) -> dict[str, str]:
    """{'champion': '3', 'previous_champion': '2', 'challenger': '4'} - empty if unregistered."""
    from mlflow import MlflowClient
    from mlflow.exceptions import MlflowException

    try:
        return {k: str(v) for k, v in MlflowClient().get_registered_model(name).aliases.items()}
    except MlflowException:
        return {}


def promote(version: str, name: str = BREACH_MODEL_NAME) -> dict[str, str]:
    """challenger -> champion; the old champion is kept as previous_champion for rollback."""
    from mlflow import MlflowClient

    client = MlflowClient()
    current = aliases(name).get("champion")
    if current and current != str(version):
        client.set_registered_model_alias(name, "previous_champion", current)
    client.set_registered_model_alias(name, "champion", str(version))
    return aliases(name)


def rollback(name: str = BREACH_MODEL_NAME) -> dict[str, str]:
    """Swap champion and previous_champion. Serving picks it up on the next revision/restart
    (RESOLVER_BREACH_MODEL_URI=models:/breach-model@champion)."""
    from mlflow import MlflowClient

    client = MlflowClient()
    a = aliases(name)
    if "previous_champion" not in a:
        raise RuntimeError("no previous_champion to roll back to")
    client.set_registered_model_alias(name, "champion", a["previous_champion"])
    client.set_registered_model_alias(name, "previous_champion", a["champion"])
    return aliases(name)
