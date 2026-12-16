"""resolver-train breach | eval-extractor

  resolver-train breach --data data/raw/baseline --eval-data data/raw/drift \
      --out artifacts/breach_model --mlflow --register --alias champion
  resolver-train eval-extractor --data data/raw/drift --backend rules --mlflow
"""

from __future__ import annotations

import argparse
import json
import warnings

from resolver.config import Settings

warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", message=".*eval_set.*")


def _round(d):
    if isinstance(d, dict):
        return {k: _round(v) for k, v in d.items()}
    return round(d, 4) if isinstance(d, float) else d


def cmd_breach(args: argparse.Namespace) -> None:
    from resolver.data.features import build_training_frame
    from resolver.extract.rules import RuleExtractor
    from resolver.models.breach import PARAMS, evaluate, train
    from resolver.sim.cli import load

    extractor = RuleExtractor()  # features come from the *production* extractor path
    df = build_training_frame(load(args.data), extractor)
    bundle = train(df, version=args.version, seed=args.seed)
    out = bundle.save(args.out)
    report = {"version": bundle.version, "test": bundle.metrics["test"],
              "sizes": bundle.metrics["sizes"]}
    drift_eval = None
    if args.eval_data:
        drift_eval = evaluate(bundle, build_training_frame(load(args.eval_data), extractor))
        report["eval"] = drift_eval
    if args.mlflow:
        from resolver.models.registry import log_breach_run

        params = {**PARAMS, "data": args.data, "extractor": extractor.model_version,
                  "seed": args.seed}
        report["mlflow"] = log_breach_run(bundle, params, drift_eval, args.register, args.alias)
    print(json.dumps(_round(report), indent=2))
    print(f"saved {out}")


def cmd_eval_extractor(args: argparse.Namespace) -> None:
    import pandas as pd

    from resolver.extract.base import get_extractor
    from resolver.extract.eval import evaluate

    notices = pd.read_parquet(f"{args.data}/notices.parquet")
    if args.limit:
        notices = notices.sample(n=min(args.limit, len(notices)), random_state=0)
    extractor = get_extractor(Settings(extractor_backend=args.backend,
                                       llm_base_url=args.llm_base_url))
    metrics = evaluate(extractor, notices)
    if args.mlflow:
        from resolver.models.registry import log_extractor_eval

        metrics["mlflow_run_id"] = log_extractor_eval(
            args.backend, extractor.model_version,
            {k: v for k, v in metrics.items() if isinstance(v, dict)},
        )
    print(json.dumps(_round(metrics), indent=2))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="resolver-train")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("breach")
    b.add_argument("--data", required=True)
    b.add_argument("--eval-data")
    b.add_argument("--out", default="artifacts/breach_model")
    b.add_argument("--version")
    b.add_argument("--seed", type=int, default=0)
    b.add_argument("--mlflow", action="store_true")
    b.add_argument("--register", action="store_true")
    b.add_argument("--alias", default=None)
    b.set_defaults(fn=cmd_breach)
    e = sub.add_parser("eval-extractor")
    e.add_argument("--data", required=True)
    e.add_argument("--backend", choices=["rules", "llm"], default="rules")
    e.add_argument("--llm-base-url", default="http://localhost:8081/v1")
    e.add_argument("--limit", type=int, default=0)
    e.add_argument("--mlflow", action="store_true")
    e.set_defaults(fn=cmd_eval_extractor)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
