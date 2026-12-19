"""Offline shadow: score the latest production traffic (no labels needed) with both models and
compare what each would have *done*. In Azure (M5) the same comparison runs on live traffic
mirrored to a shadow revision by APIM; here it replays logged served features.

The gate says the challenger is more accurate; shadow says what changes operationally. The
guard that matters: how many more notices would go to the agent path (human approvals,
reroute bookings). A model that is "better calibrated" but doubles coordinator workload is a
business decision, not an automatic promotion.
"""

from __future__ import annotations

import pandas as pd

from resolver.config import Settings
from resolver.models.breach import BreachModelBundle


def _tier(p: pd.Series, s: Settings) -> pd.Series:
    return pd.cut(p, [-0.01, s.medium_risk_threshold, s.high_risk_threshold, 1.01],
                  labels=["low", "medium", "high"]).astype(str)


def compare(champion: BreachModelBundle, challenger: BreachModelBundle, traffic: pd.DataFrame,
            settings: Settings | None = None, max_agent_rate_increase: float = 0.10) -> dict:
    s = settings or Settings()
    if traffic.empty:
        return {"n": 0, "tier_agreement": None, "agent_rate_champion": None,
                "agent_rate_challenger": None, "guard_pass": False, "note": "no shadow traffic"}
    pc = pd.Series(champion.predict_proba(traffic), index=traffic.index)
    pn = pd.Series(challenger.predict_proba(traffic), index=traffic.index)
    tc, tn = _tier(pc, s), _tier(pn, s)
    agent_c, agent_n = float((tc == "high").mean()), float((tn == "high").mean())
    out = {
        "n": len(traffic),
        "tier_agreement": round(float((tc == tn).mean()), 4),
        "mean_p_champion": round(float(pc.mean()), 4),
        "mean_p_challenger": round(float(pn.mean()), 4),
        "agent_rate_champion": round(agent_c, 4),
        "agent_rate_challenger": round(agent_n, 4),
        "max_agent_rate_increase": max_agent_rate_increase,
    }
    if "reason" in traffic:
        by = pd.DataFrame({"reason": traffic["reason"], "c": pc, "n": pn})
        g = by.groupby("reason").agg(n=("c", "size"), champion=("c", "mean"),
                                     challenger=("n", "mean"))
        g["shift"] = g["challenger"] - g["champion"]
        top = g[g["n"] >= 20].reindex(g["shift"].abs().sort_values(ascending=False).index)
        out["largest_shifts"] = top.dropna().head(3).round(3).reset_index().to_dict("records")
    out["guard_pass"] = agent_n - agent_c <= max_agent_rate_increase
    return out
