"""resolver-sim generate | replay

  resolver-sim generate --days 60 --out data/raw/baseline
  resolver-sim generate --days 20 --start-day 60 --seed 11 \
      --scenario port_strike:NLRTM,new_customs_code,carrier_format_change --drift-start 63 \
      --out data/raw/drift
  resolver-sim replay --data data/raw/drift --api http://localhost:8000 --limit 200
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pandas as pd

from resolver.sim.generator import Simulator, describe, parse_scenarios


def generate(args: argparse.Namespace) -> None:
    scenarios = parse_scenarios(args.scenario, args.drift_start or args.start_day)
    sim = Simulator(seed=args.seed, shipments_per_day=args.per_day, scenarios=scenarios)
    tables = sim.run(days=args.days, start_day=args.start_day)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_parquet(out / f"{name}.parquet", index=False)
    meta = {
        "seed": args.seed, "days": args.days, "start_day": args.start_day,
        "scenario": args.scenario, "drift_start": args.drift_start, **describe(tables),
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2, default=str))
    print(json.dumps(meta, indent=2, default=str))


def load(data_dir: str | Path) -> dict[str, pd.DataFrame]:
    d = Path(data_dir)
    return {n: pd.read_parquet(d / f"{n}.parquet") for n in ("shipments", "notices", "outcomes")}


def replay(args: argparse.Namespace) -> None:
    """Push notices (ordered by received_at) at the API or a queue - the M6 drift demo driver."""
    import httpx

    t = load(args.data)
    df = t["notices"].merge(t["shipments"], on="shipment_id").sort_values("received_at")
    if args.limit:
        df = df.head(args.limit)
    queue = None
    if args.queue:
        from resolver.adapters.queue import get_queue

        queue = get_queue()
    ok = fail = 0
    statuses: dict[int, int] = {}
    headers = {"Ocp-Apim-Subscription-Key": args.key} if getattr(args, "key", None) else {}
    with httpx.Client(base_url=args.api, timeout=60, headers=headers) as client:
        for row in df.to_dict("records"):
            body = to_triage_request(row)
            try:
                if queue is not None:
                    queue.send(args.queue, body)
                else:
                    r = client.post("/v1/triage", json=body)
                    statuses[r.status_code] = statuses.get(r.status_code, 0) + 1
                    if r.status_code in (403, 429):  # gateway said no: expected, not a failure
                        continue
                    r.raise_for_status()
                ok += 1
            except Exception as e:  # noqa: BLE001 - demo driver, keep going
                fail += 1
                print(f"failed {row['notice_id']}: {e}")
            if args.sleep:
                time.sleep(args.sleep)
    print(f"replayed ok={ok} failed={fail}" + (f" statuses={statuses}" if statuses else ""))


def to_triage_request(row: dict) -> dict:
    ship_cols = (
        "shipment_id", "carrier", "mode", "origin", "destination", "via", "priority",
        "cargo_value_usd", "weight_kg", "departed_at", "planned_transit_hours", "sla_hours",
    )
    shipment = {k: row[k] for k in ship_cols}
    shipment["via"] = shipment["via"] if isinstance(shipment["via"], str) else None
    return {
        "shipment": json.loads(json.dumps(shipment, default=str)),
        "notice": {
            "notice_id": row["notice_id"], "shipment_id": row["shipment_id"],
            "received_at": str(row["received_at"]), "source": row["source"], "text": row["text"],
        },
        "hours_since_departure": float(row["hours_since_departure"]),
    }


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="resolver-sim")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--days", type=int, default=60)
    g.add_argument("--start-day", type=int, default=0)
    g.add_argument("--per-day", type=int, default=150)
    g.add_argument("--seed", type=int, default=7)
    g.add_argument("--scenario", default="none")
    g.add_argument("--drift-start", type=int, default=None)
    g.add_argument("--out", required=True)
    g.set_defaults(fn=generate)
    r = sub.add_parser("replay")
    r.add_argument("--data", required=True)
    r.add_argument("--api", default="http://localhost:8000")
    r.add_argument("--queue", default=None, help="send to this queue instead of the API")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--sleep", type=float, default=0.0)
    r.add_argument("--key", default=None, help="gateway subscription key (M5)")
    r.set_defaults(fn=replay)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
