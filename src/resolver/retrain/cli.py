"""resolver-retrain run | simulate | sft-v2 | promote | rollback | status

  resolver-retrain simulate                     # M7 demo on the M6 simulation logs, $0
  resolver-retrain run --as-of 2026-12-15 --force --register --promote
  resolver-retrain sft-v2 --as-of 2026-11-13 --budget 300
  resolver-retrain status | rollback
  resolver-retrain extractor-eval --name v3      # score the *served* SLM on the gate suites
  resolver-retrain extractor-gate --champion v1 --challenger v3
"""

from __future__ import annotations

import argparse
import json
import os
import warnings
from pathlib import Path

import pandas as pd

warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", message=".*eval_set.*")
warnings.filterwarnings("ignore", category=FutureWarning)
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")


def _inputs(args):
    from resolver.adapters.blob import LocalBlobStore
    from resolver.data.features import build_training_frame
    from resolver.extract.rules import RuleExtractor
    from resolver.monitoring.data import load_outcomes
    from resolver.retrain.dataset import load_served_features
    from resolver.sim.cli import load

    store = LocalBlobStore(args.logs)
    served = load_served_features(store)
    outcomes = pd.concat([load_outcomes(f"{d}/outcomes.parquet")
                          for d in (args.baseline, args.drift)])
    base = build_training_frame(load(args.baseline), RuleExtractor())
    return store, served, outcomes, base


def _champion(uri: str):
    from resolver.serving.factory import load_breach_model

    return load_breach_model(uri)


def cmd_run(args):
    from resolver.retrain.pipeline import run

    store, served, outcomes, base = _inputs(args)
    res, _ = run(champion=_champion(args.champion), baseline_frame=base, served=served,
                 outcomes=outcomes, as_of=args.as_of, trigger_decision=args.trigger,
                 force=args.force, since=args.since, production_weight=args.weight,
                 register=args.register, promote=args.promote, store=store)
    print(res.to_markdown())


def cmd_simulate(args):
    """Run the pipeline weekly after the first `retrain` signal (13 Nov in the M6 simulation).
    The champion evolves: once a challenger is promoted it becomes the next run's champion."""
    from resolver.retrain.pipeline import run

    store, served, outcomes, base = _inputs(args)
    champion = _champion(args.champion)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows, reports = [], []
    for as_of in args.dates.split(","):
        res, challenger = run(champion=champion, baseline_frame=base, served=served,
                              outcomes=outcomes, as_of=as_of, force=True, since=args.since,
                              production_weight=args.weight, promote=True)
        checks = {c["check"]: c for c in res.gate.get("checks", [])}
        sig = checks.get("recent_brier_improves_significantly", {})
        rows.append({
            "as_of": as_of, "champion": res.champion_version, "outcome": res.outcome,
            "recent_holdout": res.data.get("recent_holdout_rows"),
            "pending_outcomes": res.data.get("unmatured_production_rows"),
            "brier_diff_ci": sig.get("detail", "").split("; ")[-1] if sig else "n/a",
            "worst_slice": checks.get("worst_slice_not_worse", {}).get("detail", "n/a"),
        })
        reports.append(res.to_dict())
        if res.outcome == "promoted":
            champion = challenger
    tl = pd.DataFrame(rows)
    (out / "retrain_timeline.md").write_text(tl.to_markdown(index=False))
    (out / "retrain_reports.json").write_text(json.dumps(reports, indent=2, default=str))
    print(tl.to_markdown(index=False))


def cmd_sft_v2(args):
    from resolver.monitoring.data import load_decisions
    from resolver.retrain.sft_v2 import build

    store, *_ = _inputs(args)
    decisions = load_decisions(store)
    gt = pd.concat([pd.read_parquet(f"{d}/notices.parquet") for d in (args.baseline, args.drift)])
    meta = build(decisions, gt, args.v1, args.out, args.as_of, budget=args.budget,
                 n_abstain=args.abstain, longtail_per_class=args.longtail)
    print(json.dumps(meta, indent=2, default=str))


def cmd_extractor_eval(args):
    from resolver.config import Settings
    from resolver.extract.base import get_extractor
    from resolver.retrain import extractor_gate as G

    held = pd.read_parquet(f"{args.heldout}/notices.parquet")
    base = G.fresh_baseline(pd.read_parquet(f"{args.fresh}/notices.parquet"), args.per_class)
    ex = get_extractor(Settings(extractor_backend=args.backend, llm_base_url=args.llm_base_url))
    preds = G.run_suites(ex, held, base)
    G.save(preds, Path(args.dir) / args.name)
    print(json.dumps(G.summary(preds), indent=2))


def cmd_extractor_gate(args):
    from resolver.retrain import extractor_gate as G

    res = G.evaluate(G.load(Path(args.dir) / args.champion),
                     G.load(Path(args.dir) / args.challenger))
    out = Path(args.dir) / f"gate_{args.champion}_vs_{args.challenger}.json"
    out.write_text(json.dumps(res.to_dict(), indent=2, default=str))
    print(pd.DataFrame(res.checks).to_markdown(index=False))
    print(f"\n{args.challenger}: {'PROMOTE' if res.promote else 'REJECT'} (vs {args.champion})")
    if args.mlflow:
        import mlflow

        mlflow.set_experiment("extractor-gate")
        with mlflow.start_run(run_name=f"{args.challenger}_vs_{args.champion}"):
            mlflow.set_tags({"champion": args.champion, "challenger": args.challenger,
                             "decision": "promote" if res.promote else "reject"})
            for side, m in (("champion", res.champion), ("challenger", res.challenger)):
                mlflow.log_metrics({f"{side}.{k}": v for k, v in m.items()
                                    if isinstance(v, float)})
            mlflow.log_artifact(str(out))


def cmd_status(args):
    from resolver.models.registry import aliases

    print(json.dumps(aliases(), indent=2))


def cmd_promote(args):
    from resolver.models.registry import promote

    print(json.dumps(promote(args.version), indent=2))


def cmd_rollback(args):
    from resolver.models.registry import rollback

    print(json.dumps(rollback(), indent=2))


def main(argv=None):
    p = argparse.ArgumentParser(prog="resolver-retrain")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(s):
        s.add_argument("--logs", default="reports/drift_sim/blob", help="inference log root")
        s.add_argument("--baseline", default="data/raw/baseline")
        s.add_argument("--drift", default="data/raw/drift")
        s.add_argument("--since", default="2026-10-31",
                       help="production rows from here on (first day after the training data)")

    r = sub.add_parser("run")
    common(r)
    r.add_argument("--as-of", required=True)
    r.add_argument("--champion", default="artifacts/breach_model/bundle.joblib")
    r.add_argument("--trigger", default="retrain", help="M6 decision for this window")
    r.add_argument("--force", action="store_true")
    r.add_argument("--weight", type=float, default=4.0)
    r.add_argument("--register", action="store_true")
    r.add_argument("--promote", action="store_true")
    r.set_defaults(fn=cmd_run)

    s = sub.add_parser("simulate")
    common(s)
    s.add_argument("--champion", default="artifacts/breach_model/bundle.joblib")
    s.add_argument("--dates", default="2026-11-13,2026-11-20,2026-11-27,2026-12-04,2026-12-15")
    s.add_argument("--weight", type=float, default=4.0)
    s.add_argument("--out", default="reports/retrain_sim")
    s.set_defaults(fn=cmd_simulate)

    v = sub.add_parser("sft-v2")
    common(v)
    v.add_argument("--as-of", default="2026-11-13")
    v.add_argument("--budget", type=int, default=300)
    v.add_argument("--abstain", type=int, default=200)
    v.add_argument("--v1", default="data/sft/v1")
    v.add_argument("--out", default="data/sft/v2")
    v.add_argument("--longtail", type=int, default=0,
                   help="v3: fresh examples per class, spread over every long-tail template")
    v.set_defaults(fn=cmd_sft_v2)

    xe = sub.add_parser("extractor-eval")
    xe.add_argument("--name", required=True, help="label for the served model, e.g. v1/v2/v3")
    xe.add_argument("--backend", choices=["rules", "llm"], default="llm")
    xe.add_argument("--llm-base-url", default="http://localhost:8081/v1")
    xe.add_argument("--heldout", default="data/sft/v2/heldout")
    xe.add_argument("--fresh", default="data/raw/baseline_fresh")
    xe.add_argument("--per-class", type=int, default=80)
    xe.add_argument("--dir", default="reports/extractor")
    xe.set_defaults(fn=cmd_extractor_eval)

    xg = sub.add_parser("extractor-gate")
    xg.add_argument("--champion", required=True)
    xg.add_argument("--challenger", required=True)
    xg.add_argument("--dir", default="reports/extractor")
    xg.add_argument("--mlflow", action="store_true")
    xg.set_defaults(fn=cmd_extractor_gate)

    sub.add_parser("status").set_defaults(fn=cmd_status)
    pr = sub.add_parser("promote")
    pr.add_argument("version")
    pr.set_defaults(fn=cmd_promote)
    sub.add_parser("rollback").set_defaults(fn=cmd_rollback)

    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
