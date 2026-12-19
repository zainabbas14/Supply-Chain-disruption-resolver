"""M7 retraining pipeline for the breach model.

  trigger (M6 decision == retrain, or --force)
    -> dataset: original training set + production rows with outcomes known by as_of
       (served features, label-time split, production rows up-weighted)
    -> train challenger
    -> gate vs champion (bootstrap-significant improvement, no baseline regression, slices)
    -> shadow on the latest traffic (what would change operationally; agent-rate guard)
    -> register challenger in MLflow; promote to @champion only if gate AND guard pass
       (old champion kept as @previous_champion -> one-command rollback)

Every run writes a report saying what happened and why - including "held: label-limited",
which in the M7 simulation is the correct answer for the first weeks after drift begins.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

import pandas as pd

from resolver.adapters.blob import BlobStore
from resolver.models.breach import BreachModelBundle, train
from resolver.monitoring.policy import suspect_mask
from resolver.retrain import dataset, gate, shadow


@dataclass
class RetrainResult:
    as_of: str
    outcome: str  # skipped | rejected | needs_approval | promoted | registered
    champion_version: str
    challenger_version: str | None = None
    data: dict = field(default_factory=dict)
    gate: dict = field(default_factory=dict)
    shadow: dict = field(default_factory=dict)
    registry: dict = field(default_factory=dict)
    recommendation: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def to_markdown(self) -> str:
        lines = [f"## Retrain run as of {self.as_of}: **{self.outcome}**",
                 f"Champion `{self.champion_version}` vs challenger `{self.challenger_version}`",
                 "", self.recommendation, ""]
        if self.gate.get("checks"):
            lines += ["| Gate check | Result | Detail |", "|---|---|---|"]
            lines += [f"| {c['check']} | {'pass' if c['pass'] else '**fail**'} | {c['detail']} |"
                      for c in self.gate["checks"]]
        if self.shadow:
            s = self.shadow
            lines += ["", f"Shadow on {s.get('n')} recent decisions: tier agreement "
                      f"{s.get('tier_agreement')}, agent-path rate {s.get('agent_rate_champion')}"
                      f" → {s.get('agent_rate_challenger')} (guard "
                      f"{'pass' if s.get('guard_pass') else 'FAIL'})"]
        d = self.data
        if d:
            lines += ["", f"Training rows: {d.get('baseline_train_rows')} baseline + "
                      f"{d.get('production_train_rows')} production "
                      f"({d.get('production_train_suspect_rows')} suspect, weight "
                      f"{d.get('production_weight')}x); recent holdout "
                      f"{d.get('recent_holdout_rows')}; outcomes still pending "
                      f"{d.get('unmatured_production_rows')}."]
        return "\n".join(lines)


def _recommend(res: RetrainResult) -> str:
    if res.outcome == "promoted":
        return (f"Promoted `{res.challenger_version}` to @champion. Roll back with "
                "`resolver-retrain rollback`; serving picks it up on the next revision.")
    if res.outcome == "needs_approval":
        return ("Gate passed but the challenger changes coordinator workload beyond the guard "
                "(agent-path rate). Registered as @challenger; promote manually after review.")
    if res.outcome == "registered":
        return "Gate passed; registered as @challenger (promotion not requested)."
    if res.outcome == "skipped":
        return "Monitor decision is not `retrain`; nothing trained."
    failed = [c["check"] for c in res.gate.get("checks", []) if not c["pass"]]
    pending = res.data.get("unmatured_production_rows", 0)
    msg = (f"Held champion: {', '.join(failed)}. Breach-model retraining is label-limited - "
           f"{pending} production outcomes are still pending, and drifted shipments (long "
           "voyages) report last. Re-run as outcomes mature.")
    if "enough_recent_rows" not in failed:
        msg += (" Fast lever meanwhile: review suspect notices and retrain the extractor "
                "(`resolver-retrain sft-v2`) so drifted notices get correct reason codes and the "
                "deterministic playbooks (e.g. strike delay x2) apply immediately.")
    return msg


def run(
    *,
    champion: BreachModelBundle,
    baseline_frame: pd.DataFrame,
    served: pd.DataFrame,
    outcomes: pd.DataFrame,
    as_of,
    trigger_decision: str = "retrain",
    force: bool = False,
    since=None,
    holdout_days: int = 7,
    shadow_days: int = 3,
    production_weight: float = 4.0,
    min_recent: int = 100,
    register: bool = False,
    promote: bool = False,
    store: BlobStore | None = None,
) -> tuple[RetrainResult, BreachModelBundle | None]:
    as_of = pd.Timestamp(as_of)
    res = RetrainResult(as_of=str(as_of), outcome="skipped", champion_version=champion.version)
    if trigger_decision != "retrain" and not force:
        res.recommendation = _recommend(res)
        return res, None

    data = dataset.build(baseline_frame, served, outcomes, as_of, holdout_days=holdout_days,
                         since=since, production_weight=production_weight)
    res.data = data.stats
    challenger = train(data.train, version=f"breach-retrain-{as_of:%Y%m%d}")
    res.challenger_version = challenger.version
    g = gate.evaluate(champion, challenger, data.recent_holdout, data.baseline_holdout,
                      min_recent=min_recent)
    res.gate = g.to_dict()

    recent = served[(served["received_at"] >= as_of - pd.Timedelta(days=shadow_days))
                    & (served["received_at"] < as_of)]
    res.shadow = shadow.compare(champion, challenger, recent)
    res.shadow["suspect_share"] = (round(float(suspect_mask(recent).mean()), 4)
                                   if len(recent) else None)

    if not g.promote:
        res.outcome = "rejected"
    elif not res.shadow.get("guard_pass"):
        res.outcome = "needs_approval"
    else:
        res.outcome = "promoted" if promote else "registered"

    if register and res.outcome in ("promoted", "registered", "needs_approval"):
        from resolver.models.registry import log_breach_run
        from resolver.models.registry import promote as promote_alias

        info = log_breach_run(challenger, {"as_of": str(as_of), **data.stats},
                              extra_metrics={"gate": g.challenger}, register=True,
                              alias="challenger")
        res.registry = {"registered_version": info.get("registered_version")}
        if res.outcome == "promoted":
            res.registry["aliases"] = promote_alias(info["registered_version"])

    res.recommendation = _recommend(res)
    if store is not None:
        key = f"retraining/{as_of:%Y-%m-%d}/report.json"
        store.put(key, json.dumps(res.to_dict(), indent=2, default=str).encode())
    return res, challenger
