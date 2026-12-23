import os
import warnings

import pytest

os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
os.environ.setdefault("DO_NOT_TRACK", "true")
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
warnings.filterwarnings("ignore")

DRIFT = "port_strike:NLRTM,new_customs_code,carrier_format_change"

# Tests must not depend on the developer's shell: `export RESOLVER_GATEWAY_SECRET=...` for the
# compose demo made every API test answer 401. Drop all RESOLVER_* settings before anything
# reads them (get_settings is cached for the process).
for _k in [k for k in os.environ if k.startswith("RESOLVER_")]:
    del os.environ[_k]


@pytest.fixture(scope="session")
def baseline_tables():
    from resolver.sim.generator import Simulator

    return Simulator(seed=3, shipments_per_day=80).run(days=30)


@pytest.fixture(scope="session")
def drift_tables():
    from resolver.sim.generator import Simulator, parse_scenarios

    sims = Simulator(seed=4, shipments_per_day=80, scenarios=parse_scenarios(DRIFT, start_day=32))
    return sims.run(days=10, start_day=30)


@pytest.fixture(scope="session")
def train_frame(baseline_tables):
    from resolver.data.features import build_training_frame
    from resolver.extract.rules import RuleExtractor

    return build_training_frame(baseline_tables, RuleExtractor())


@pytest.fixture(scope="session")
def bundle(train_frame):
    from resolver.models.breach import train

    return train(train_frame, version="breach-test")


@pytest.fixture
def service(bundle, tmp_path):
    from resolver.adapters.blob import LocalBlobStore
    from resolver.agent.rag import BM25Retriever
    from resolver.agent.router import TriageService
    from resolver.agent.routes import RouteOptimizer
    from resolver.config import Settings
    from resolver.extract.rules import RuleExtractor

    return TriageService(
        extractor=RuleExtractor(), breach=bundle, optimizer=RouteOptimizer(),
        retriever=BM25Retriever(), blob=LocalBlobStore(tmp_path / "blob"), settings=Settings(),
    )


def make_request(tables, predicate=None):
    from resolver.schemas import TriageRequest
    from resolver.sim.cli import to_triage_request

    df = tables["notices"].merge(tables["shipments"], on="shipment_id")
    if predicate is not None:
        df = df[predicate(df)]
    return TriageRequest(**to_triage_request(df.iloc[0].to_dict()))
