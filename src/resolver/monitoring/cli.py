"""resolver-monitor run | simulate

run       evaluate one window of a real inference log (local dir or Azure blob via RESOLVER_*):
  resolver-monitor run --outcomes data/raw/drift/outcomes.parquet \
      --ref 2026-10-25:2026-10-30 --cur 2026-11-05:2026-11-06

simulate  end-to-end drift demo, $0 and offline: replay the baseline tail + drift period through
          the real TriageService (in-process), then evaluate day by day:
  resolver-monitor simulate --out reports/drift_sim
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import pandas as pd

from resolver.adapters.blob import LocalBlobStore, get_blob_store
from resolver.monitoring.data import load_decisions, load_outcomes
from resolver.monitoring.policy import evaluate_window

DECISION_ORDER = {
    "insufficient_data": -1, "ok": 0, "investigate": 1, "collect_labels": 2, "retrain": 3,
}


def _span(s: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    a, _, b = s.partition(":")
    return pd.Timestamp(a), pd.Timestamp(b)


def cmd_run(args: argparse.Namespace) -> None:
    store = LocalBlobStore(args.blob_root) if args.blob_root else get_blob_store()
    decisions = load_decisions(store)
    outcomes = load_outcomes(args.outcomes)
    r0, r1 = _span(args.ref)
    c0, c1 = _span(args.cur)
    rep = evaluate_window(decisions, outcomes, r0, r1, c0, c1, as_of=args.as_of or c1,
                          feedback_count=len(store.list("feedback/")),
                          min_labels=args.min_labels,
                          calib_start=pd.Timestamp(args.calib_start) if args.calib_start else None)
    print(rep.to_markdown())
    if args.write:
        key = f"monitoring/{rep.window_end[:10]}/report.json"
        store.put(key, json.dumps(rep.to_dict(), indent=2).encode())
        print(f"\nwrote {key}")


def _replay(baseline: str, drift: str, out: Path, tail_days: int, per_day: int | None,
            extractor: str, model: str) -> LocalBlobStore:
    from resolver.agent.rag import BM25Retriever
    from resolver.agent.router import TriageService
    from resolver.agent.routes import RouteOptimizer
    from resolver.config import Settings
    from resolver.extract.base import get_extractor
    from resolver.extract.rules import RuleExtractor
    from resolver.schemas import TriageRequest
    from resolver.serving.factory import load_breach_model
    from resolver.sim.cli import load, to_triage_request

    # Steady state: replay *every* notice received from `tail_days` before the first drift-period
    # departure onwards - in production, traffic from older shipments keeps arriving alongside new
    # ones. (Selecting by departure date instead creates an artificial ramp-up that MMD and PSI
    # correctly flag as a distribution change - a replay artifact, not drift.)
    drift_t = load(drift)
    drift_start = drift_t["shipments"]["departed_at"].min().floor("D")
    parts = []
    for t in (load(baseline), drift_t):
        df = t["notices"].merge(t["shipments"], on="shipment_id")
        parts.append(df[df["received_at"] >= drift_start - pd.Timedelta(days=tail_days)])
    df = pd.concat(parts).sort_values("received_at")
    if per_day:  # for the slow SLM path: sample N notices per day
        df = (df.assign(_d=df["received_at"].dt.floor("D")).groupby("_d", group_keys=False)
                .apply(lambda g: g.sample(min(per_day, len(g)), random_state=0))
                .drop(columns="_d").sort_values("received_at"))

    shutil.rmtree(out / "blob", ignore_errors=True)
    store = LocalBlobStore(out / "blob")
    s = Settings(extractor_backend=extractor)
    primary = get_extractor(s)
    svc = TriageService(
        extractor=primary, breach=load_breach_model(model, s), optimizer=RouteOptimizer(),
        retriever=BM25Retriever(), blob=store, settings=s,
        shadow=RuleExtractor() if primary.backend != "rules" else None,
    )
    for row in df.to_dict("records"):
        svc.triage(TriageRequest(**to_triage_request(row)))
    print(f"replayed {len(df)} notices through TriageService ({extractor})")
    return store


def cmd_simulate(args: argparse.Namespace) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    store = _replay(args.baseline, args.drift, out, args.tail_days, args.per_day,
                    args.extractor, args.model)
    decisions = load_decisions(store)
    outcomes = pd.concat([load_outcomes(f"{args.baseline}/outcomes.parquet"),
                          load_outcomes(f"{args.drift}/outcomes.parquet")])

    # Reference = traffic before the first drift-period departure, so it can't contain drift.
    from resolver.sim.cli import load

    ref_end = load(args.drift)["shipments"]["departed_at"].min().floor("D")
    start = ref_end - pd.Timedelta(days=args.ref_days)
    per_day = decisions.groupby(decisions["received_at"].dt.floor("D")).size()
    busy = per_day[(per_day.index >= ref_end) & (per_day >= args.min_daily)]
    days = pd.date_range(ref_end, busy.index.max(), freq="D")  # trailing trickle is dropped
    rows, reports = [], []
    for d in days:
        cur_end = d + pd.Timedelta(days=1)
        rep = evaluate_window(
            decisions, outcomes, start, ref_end, d, cur_end, as_of=cur_end,
            last_trained_at=ref_end, min_labels=args.min_labels,
            calib_start=cur_end - pd.Timedelta(days=args.calib_days),
        )
        reports.append(rep)
        by = {s.name: s for s in rep.signals}
        rows.append({
            "day": d.strftime("%Y-%m-%d"),
            "n": by["extractor_drift"].n,
            by["extractor_drift"].detail.get("metric", "extractor_drift"):
                by["extractor_drift"].value,
            "low_conf_rate": by["low_confidence_rate"].value,
            "text_mmd_p": by["text_mmd"].detail.get("p_value"),
            "pred_psi": by["prediction_psi"].value,
            "calib_gap": by["calibration"].value,
            "calib_n": by["calibration"].n,
            "suspect_labels": rep.new_labels,
            "all_labels": rep.matured_labels_all,
            "decision": rep.decision,
        })
    tl = pd.DataFrame(rows)
    tl.to_csv(out / "timeline.csv", index=False)
    (out / "timeline.md").write_text(tl.to_markdown(index=False))
    (out / "reports.json").write_text(json.dumps([r.to_dict() for r in reports], indent=2))
    first = {k: tl.loc[tl.decision == k, "day"].min() for k in DECISION_ORDER}
    summary = {"reference": [str(start.date()), str(ref_end.date())],
               "first_day_per_decision": {k: (None if pd.isna(v) else v) for k, v in first.items()}}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    onset = None
    meta = Path(args.drift) / "meta.json"
    drift_day = json.loads(meta.read_text()).get("drift_start") if meta.exists() else None
    if drift_day is not None:  # simulator epoch is 2026-09-01 (sim.generator.Simulator.start)
        onset = pd.Timestamp("2026-09-01") + pd.Timedelta(days=drift_day)
        summary["drift_onset"] = str(onset.date())
        (out / "summary.json").write_text(json.dumps(summary, indent=2))
    _plot(tl, out, onset)
    print(tl.to_markdown(index=False))
    print(json.dumps(summary, indent=2))


def _plot(tl: pd.DataFrame, out: Path, onset: pd.Timestamp | None = None) -> None:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    metric = "shadow_disagreement_rate" if "shadow_disagreement_rate" in tl else "unknown_rate"
    fig, ax = plt.subplots(figsize=(10, 4.2))
    x = pd.to_datetime(tl["day"])
    ax.plot(x, tl[metric], marker="o", ms=3, label=metric.replace("_", " "))
    ax.plot(x, tl["low_conf_rate"], marker="o", ms=3, label="low-confidence rate")
    ax.plot(x, tl["pred_psi"], marker="o", ms=3, label="prediction PSI")
    ax.plot(x, tl["calib_gap"], marker="o", ms=3, label="calibration gap (matured labels)")
    for d, dec in zip(x, tl["decision"], strict=True):
        if dec in ("collect_labels", "retrain"):
            ax.axvspan(d, d + pd.Timedelta(days=1), alpha=0.08,
                       color="tab:red" if dec == "retrain" else "tab:orange")
    if onset is not None:
        ax.axvline(onset, color="black", ls="--", lw=1)
        ax.annotate("drift onset", (onset, ax.get_ylim()[1] * 0.9), xytext=(4, 0),
                    textcoords="offset points", fontsize=8)
    ax.set_ylabel("signal value")
    ax.set_title("Drift signals per day (shaded: orange = collect_labels, red = retrain)")
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(alpha=0.3)
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(out / "timeline.png", dpi=130)
    plt.close(fig)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="resolver-monitor")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--outcomes", required=True)
    r.add_argument("--ref", required=True, help="START:END reference window")
    r.add_argument("--cur", required=True, help="START:END current window")
    r.add_argument("--as-of")
    r.add_argument("--calib-start")
    r.add_argument("--blob-root", help="local log dir; default: RESOLVER_* blob settings")
    r.add_argument("--min-labels", type=int, default=200)
    r.add_argument("--write", action="store_true", help="store report under monitoring/")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("simulate")
    s.add_argument("--baseline", default="data/raw/baseline")
    s.add_argument("--drift", default="data/raw/drift")
    s.add_argument("--model", default="artifacts/breach_model/bundle.joblib")
    s.add_argument("--extractor", choices=["rules", "llm"], default="rules")
    s.add_argument("--per-day", type=int, default=None, help="sample N notices/day (SLM path)")
    s.add_argument("--tail-days", type=int, default=7)
    s.add_argument("--ref-days", type=int, default=5)
    s.add_argument("--calib-days", type=int, default=10)
    s.add_argument("--min-labels", type=int, default=200)
    s.add_argument("--min-daily", type=int, default=30, help="drop trailing days below this")
    s.add_argument("--out", default="reports/drift_sim")
    s.set_defaults(fn=cmd_simulate)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
