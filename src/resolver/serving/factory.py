from __future__ import annotations

from pathlib import Path

from resolver.adapters.blob import get_blob_store
from resolver.agent.rag import BM25Retriever
from resolver.agent.router import TriageService
from resolver.agent.routes import RouteOptimizer
from resolver.config import Settings, get_settings
from resolver.extract.base import get_extractor
from resolver.models.breach import BreachModelBundle


def load_breach_model(uri: str) -> BreachModelBundle:
    """Local path, or an MLflow model URI (e.g. models:/breach-model@champion)."""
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
        breach=load_breach_model(s.breach_model_uri),
        optimizer=RouteOptimizer(),
        retriever=BM25Retriever(),
        blob=get_blob_store(s),
        settings=s,
    )
