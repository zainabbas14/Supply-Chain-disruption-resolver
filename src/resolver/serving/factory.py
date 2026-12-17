from __future__ import annotations

import tempfile
from pathlib import Path

from resolver.adapters.blob import get_blob_store
from resolver.agent.rag import BM25Retriever
from resolver.agent.router import TriageService
from resolver.agent.routes import RouteOptimizer
from resolver.config import Settings, get_settings
from resolver.extract.base import get_extractor
from resolver.models.breach import BreachModelBundle


def load_breach_model(uri: str, settings: Settings | None = None) -> BreachModelBundle:
    """Resolve a model bundle from:
      - a local path:     artifacts/breach_model/bundle.joblib
      - an MLflow URI:    models:/breach-model@champion
      - blob storage:     blob://<container>/<path>
        (Azure: managed identity over the private endpoint;
         local backend: <blob_local_root>/<container>/<path>)
    """
    if uri.startswith("blob://"):
        s = settings or get_settings()
        container, _, key = uri.removeprefix("blob://").partition("/")
        if not container or not key:
            raise ValueError(f"expected blob://<container>/<path>, got {uri!r}")
        if s.blob_backend == "local":
            store, key = get_blob_store(s), f"{container}/{key}"
        else:
            store = get_blob_store(s.model_copy(update={"blob_container": container}))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bundle.joblib"
            path.write_bytes(store.get(key))
            return BreachModelBundle.load(path)
    if uri.startswith(("models:/", "runs:/")):
        import mlflow

        local = Path(mlflow.artifacts.download_artifacts(uri))
        found = next(local.rglob("bundle.joblib"))
        return BreachModelBundle.load(found)
    return BreachModelBundle.load(uri)


def build_service(settings: Settings | None = None) -> TriageService:
    s = settings or get_settings()
    primary = get_extractor(s)
    shadow = None
    if primary.backend != "rules":
        from resolver.extract.rules import RuleExtractor

        shadow = RuleExtractor()
    return TriageService(
        extractor=primary,
        shadow=shadow,
        breach=load_breach_model(s.breach_model_uri, s),
        optimizer=RouteOptimizer(),
        retriever=BM25Retriever(),
        blob=get_blob_store(s),
        settings=s,
    )
