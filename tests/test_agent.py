import re
from datetime import datetime
from importlib import resources

from resolver.agent import terms as K
from resolver.agent.rag import BM25Retriever, build_query
from resolver.agent.routes import RouteOptimizer
from resolver.schemas import Extraction, Shipment
from resolver.taxonomy import Mode, Reason


def _ship(**kw):
    base = dict(shipment_id="S1", carrier="Oceanic Line", mode=Mode.OCEAN, origin="SGSIN",
                destination="NLRTM", priority="critical", cargo_value_usd=900_000,
                weight_kg=12_000, departed_at=datetime(2026, 12, 1), planned_transit_hours=550,
                sla_hours=594)
    return Shipment(**{**base, **kw})


def test_strike_at_destination_offers_alternate_ports_and_doubles_estimate():
    ext = Extraction(reason_code=Reason.LABOR_STRIKE, port="NLRTM", est_delay_hours=60,
                     confidence=0.9)
    opts = RouteOptimizer().options(_ship(), ext, hours_since=200)
    kinds = [o.kind for o in opts]
    assert "reroute_port" in kinds
    reroutes = [o for o in opts if o.kind == "reroute_port"]
    assert all(o.path[-1] == "NLRTM" and o.path[-2] in K.ALTERNATE_PORTS["NLRTM"]
               for o in reroutes)
    wait = next(o for o in opts if o.kind == "wait")
    assert any("doubled" in n for n in wait.notes)
    feasible = [o.total_score_usd for o in opts if o.feasible]
    assert feasible == sorted(feasible)
    assert [o.option_id for o in opts] == [f"opt-{i}" for i in range(1, len(opts) + 1)]


def test_transit_port_disruption_routes_around():
    ext = Extraction(reason_code=Reason.PORT_CONGESTION, port="AEJEA", est_delay_hours=200,
                     confidence=0.9)
    ship = _ship(origin="INNSA", destination="NLRTM", planned_transit_hours=500, sla_hours=540)
    opts = RouteOptimizer().options(ship, ext, hours_since=10)
    reroute = [o for o in opts if o.kind == "reroute_port"]
    assert reroute and "AEJEA" not in reroute[0].path


def test_ch7_expedite_is_infeasible_but_h1_is_not():
    ship = _ship(destination="USLAX", origin="CNSHA", planned_transit_hours=330, sla_hours=360)
    ch7 = RouteOptimizer().options(ship, Extraction(reason_code=Reason.CUSTOMS_HOLD,
                                                    port="USLAX", hold_code="CH7",
                                                    est_delay_hours=50, confidence=0.9), 300)
    h1 = RouteOptimizer().options(ship, Extraction(reason_code=Reason.CUSTOMS_HOLD,
                                                   port="USLAX", hold_code="H1",
                                                   est_delay_hours=50, confidence=0.9), 300)
    assert not next(o for o in ch7 if o.kind == "expedite_customs").feasible
    assert next(o for o in h1 if o.kind == "expedite_customs").feasible


def test_terms_match_knowledge_base():
    """Numbers the optimizer uses must be the numbers the cited docs state."""
    kb = " ".join(
        f.read_text() for f in (resources.files("resolver.agent") / "knowledge").iterdir()
        if f.name.endswith(".md")
    )
    for n in ["25", "90", "300", "20%", "1,500", "0.04", "3,000", "25%", "800", "0.01", "450"]:
        assert re.search(re.escape(n), kb), n


def test_rag_finds_ch7_bulletin_and_strike_playbook():
    r = BM25Retriever()
    ch7 = r.search(build_query(_ship(), Extraction(reason_code=Reason.CUSTOMS_HOLD,
                                                   hold_code="CH7", port="USLAX")))
    assert ch7[0].doc_id == "CUS-BUL-2026-12"
    strike = r.search(build_query(_ship(), Extraction(reason_code=Reason.LABOR_STRIKE,
                                                      port="NLRTM")), k=5)
    assert {"OPS-LABOR-2026", "CC-OCL-2026"} & {c.doc_id for c in strike}
