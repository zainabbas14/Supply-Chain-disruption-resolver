import pandas as pd

from resolver.schemas import Notice, Shipment
from resolver.sim.generator import Simulator, parse_scenarios
from resolver.sim.world import shortest_path
from resolver.taxonomy import Mode


def test_deterministic_with_seed():
    a = Simulator(seed=9, shipments_per_day=20).run(3)
    b = Simulator(seed=9, shipments_per_day=20).run(3)
    pd.testing.assert_frame_equal(a["notices"], b["notices"])


def test_rows_validate_against_schemas(baseline_tables):
    ship = baseline_tables["shipments"].iloc[0].to_dict()
    ship["via"] = ship["via"] if isinstance(ship["via"], str) else None
    Shipment(**ship)
    n = baseline_tables["notices"].iloc[0].to_dict()
    Notice(**{k: n[k] for k in Notice.model_fields})


def test_labels_arrive_after_departure_and_notice(baseline_tables):
    t = baseline_tables
    df = t["notices"].merge(t["outcomes"], on="shipment_id").merge(t["shipments"], on="shipment_id")
    assert (df.label_available_at > df.received_at).all()
    assert (df.received_at > df.departed_at).all()


def test_baseline_has_no_drift_vocabulary(baseline_tables):
    n = baseline_tables["notices"]
    assert set(n.drift_tag) == {"baseline"}
    assert "LABOR_STRIKE" not in set(n.gt_reason_code)
    assert "CH7" not in set(n.gt_hold_code.dropna())


def test_drift_only_after_start_day(drift_tables):
    n = drift_tables["notices"].merge(drift_tables["shipments"], on="shipment_id")
    day = (n.departed_at - pd.Timestamp("2026-09-01")).dt.days
    assert (n[day < 32].drift_tag == "baseline").all()
    after = n[day >= 34]
    assert {"port_strike", "new_customs_code", "carrier_format_change"} <= set(after.drift_tag)


def test_strike_breaches_more(drift_tables):
    t = drift_tables
    df = t["notices"].merge(t["outcomes"], on="shipment_id")
    strike = df[df.drift_tag == "port_strike"].breached.mean()
    base = df[df.drift_tag == "baseline"].breached.mean()
    assert strike > base + 0.15


def test_shortest_path_avoids_node():
    p = shortest_path("SGSIN", "NLRTM", Mode.OCEAN)
    alt = shortest_path("SGSIN", "DEHAM", Mode.OCEAN, avoid=frozenset({"NLRTM"}))
    assert p is not None and alt is not None
    assert "NLRTM" not in alt.nodes


def test_parse_scenarios():
    s = parse_scenarios("port_strike:USLAX,carrier_format_change", 5)
    assert [x.kind for x in s] == ["port_strike", "carrier_format_change"]
    assert s[0].params["port"] == "USLAX"
    assert s[0].intensity(4) == 0 and s[0].intensity(7) == 1.0
