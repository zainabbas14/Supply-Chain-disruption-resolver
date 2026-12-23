import json

import pytest
from fastapi.testclient import TestClient

from resolver.adapters.queue import InMemoryQueue
from resolver.serving.app import app
from resolver.serving.worker import process_batch
from tests.conftest import make_request


@pytest.fixture
def client(service):
    app.state.service = service
    with TestClient(app) as c:
        yield c
    app.state.service = None


def test_health_and_version(client):
    assert client.get("/health").json()["status"] == "ok"
    v = client.get("/version").json()
    assert v["breach_model"] == "breach-test" and v["extractor"].startswith("rules")


def test_triage_low_risk_status_update(client, baseline_tables):
    req = make_request(baseline_tables, lambda d: d.gt_reason_code == "NONE")
    r = client.post("/v1/triage", json=req.model_dump(mode="json")).json()
    assert r["extraction"]["extraction"]["reason_code"] in ("NONE", "UNKNOWN")
    if r["route"] == "log_only":
        assert r["options"] == [] and r["status"] == "closed"


def test_triage_strike_goes_to_agent_with_options_and_citations(client, drift_tables):
    req = make_request(drift_tables, lambda d: (d.drift_tag == "port_strike")
                       & (d.cargo_value_usd > 250_000))
    r = client.post("/v1/triage", json=req.model_dump(mode="json")).json()
    assert r["route"] == "agent" and r["status"] == "pending_approval"
    assert r["options"] and r["citations"] and "approval" in r["explanation"]


def test_inference_log_written(client, service, baseline_tables):
    req = make_request(baseline_tables)
    client.post("/v1/triage", json=req.model_dump(mode="json"))
    keys = service.blob.list("inference/")
    assert keys
    rec = json.loads(service.blob.get(keys[0]).decode().splitlines()[-1])
    assert {"features", "extraction", "breach_probability", "breach_model_version",
            "notice_text"} <= rec.keys()


def test_feedback_stored(client, service):
    r = client.post("/v1/feedback", json={
        "request_id": "abc", "reviewer": "coordinator-1",
        "corrected_extraction": {"reason_code": "LABOR_STRIKE", "port": "NLRTM"},
        "approved_option_id": "opt-2"})
    assert r.status_code == 202
    assert service.blob.list("feedback/")


def test_score_endpoint(client, baseline_tables):
    req = make_request(baseline_tables)
    r = client.post("/v1/score", json=req.model_dump(mode="json")).json()
    assert 0.0 <= r["breach_probability"] <= 1.0


def test_503_when_models_missing():
    app.state.service, app.state.load_error = None, "boom"
    c = TestClient(app)  # no lifespan -> no load attempt
    assert c.post("/v1/extract", json={"text": "x"}).status_code == 503


def test_worker_processes_escalates_and_dead_letters(service, drift_tables):
    q = InMemoryQueue()
    good = make_request(drift_tables, lambda d: (d.drift_tag == "port_strike")
                        & (d.cargo_value_usd > 250_000))
    q.send("notices", good.model_dump(mode="json"))
    q.send("notices", {"garbage": True})
    stats = process_batch(service, q, "notices", "escalations", wait_s=0)
    assert stats == {"processed": 1, "escalated": 1, "dead_lettered": 1, "failed": 0}
    assert q.depth("escalations") == 1


def test_shadow_rules_disagreement_is_logged(bundle, tmp_path, drift_tables):
    """With an SLM primary, rules run in shadow and the log records whether they disagree."""
    from resolver.adapters.blob import LocalBlobStore
    from resolver.agent.rag import BM25Retriever
    from resolver.agent.router import TriageService
    from resolver.agent.routes import RouteOptimizer
    from resolver.config import Settings
    from resolver.extract.rules import RuleExtractor
    from resolver.schemas import Extraction, ExtractionResult
    from resolver.taxonomy import Reason

    class FakeSLM:
        backend, model_version = "llm", "extractor-test"

        def extract(self, text):
            return ExtractionResult(extraction=Extraction(reason_code=Reason.LABOR_STRIKE,
                                                          port="NLRTM", confidence=0.9),
                                    backend="llm", model_version="extractor-test")

    svc = TriageService(extractor=FakeSLM(), shadow=RuleExtractor(), breach=bundle,
                        optimizer=RouteOptimizer(), retriever=BM25Retriever(),
                        blob=LocalBlobStore(tmp_path / "b"), settings=Settings())
    svc.triage(make_request(drift_tables, lambda d: d.drift_tag == "port_strike"))
    rec = json.loads(svc.blob.get(svc.blob.list("inference/")[0]).decode().splitlines()[-1])
    assert rec["shadow_reason"] == "UNKNOWN" and rec["shadow_disagrees"] is True


def test_fetch_model_from_local_blob_is_atomic(tmp_path, monkeypatch):
    """M8 init container: blob://<container>/<path> -> file, md5 logged, no partial file left."""
    import hashlib

    from resolver.config import get_settings
    from resolver.serving.fetch_model import fetch

    root = tmp_path / "blob"
    (root / "models" / "extractor").mkdir(parents=True)
    payload = b"GGUF" + bytes(range(256)) * 50_000  # ~12.8 MB, several chunks
    (root / "models" / "extractor" / "v3.gguf").write_bytes(payload)
    monkeypatch.setenv("RESOLVER_BLOB_BACKEND", "local")
    monkeypatch.setenv("RESOLVER_BLOB_LOCAL_ROOT", str(root))
    get_settings.cache_clear()
    try:
        out = fetch("blob://models/extractor/v3.gguf", tmp_path / "srv" / "extractor.gguf")
    finally:
        get_settings.cache_clear()
    dst = tmp_path / "srv" / "extractor.gguf"
    assert dst.read_bytes() == payload and out["bytes"] == len(payload)
    assert out["md5"] == hashlib.md5(payload).hexdigest()
    assert not list((tmp_path / "srv").glob("*.part"))
    import pytest

    with pytest.raises(ValueError):
        fetch("s3://x/y", tmp_path / "z")
