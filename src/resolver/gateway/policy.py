"""Gateway policy: teams (subscriptions), limits and shadow mirroring, from a TOML file.

Deliberately the subset Azure API Management's *Consumption* tier can enforce natively, so the
local gateway and APIM behave the same (infra/terraform/apim.tf renders the same numbers into
APIM policies):

  local policy                      APIM (Consumption)
  team + subscription key           product + subscription (Ocp-Apim-Subscription-Key)
  rate_limit_calls / _period_s      <rate-limit calls=.. renewal-period=..>   (per subscription)
  quota_calls (per day)             <quota calls=.. renewal-period=86400>     (per subscription)
  token_budget (per day)            <set-header x-team-token-budget>; enforced by the API
  shadow sample / paths             <send-one-way-request> to the shadow revision

Keys are never in the file: each team names an env var (Key Vault named value in Azure).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Team:
    name: str
    key: str
    rate_limit_calls: int = 60
    rate_limit_period_s: int = 60
    quota_calls: int = 10_000  # per UTC day
    token_budget: int = 0  # LLM tokens per UTC day, 0 = unlimited


@dataclass(frozen=True)
class Shadow:
    url: str = ""
    sample: float = 0.0
    paths: tuple[str, ...] = ("/v1/triage", "/v1/extract")
    timeout_s: float = 60.0


@dataclass(frozen=True)
class Policy:
    primary_url: str
    teams: tuple[Team, ...]
    shadow: Shadow = field(default_factory=Shadow)
    gateway_secret: str = ""
    cost_per_1k_tokens_usd: float = 0.0  # showback rates, see ADR-007
    cost_per_call_usd: float = 0.0
    timeout_s: float = 60.0

    def team_for_key(self, key: str) -> Team | None:
        return next((t for t in self.teams if key and t.key == key), None)


def load_policy(path: str | Path, env: dict[str, str] | None = None) -> Policy:
    env = dict(os.environ if env is None else env)
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))

    def resolve(value: str) -> str:  # "${VAR}" or "${VAR:-default}" -> env, else literal
        if value.startswith("${") and value.endswith("}"):
            name, _, default = value[2:-1].partition(":-")
            return env.get(name, default)
        return value

    teams = []
    for t in raw.get("team", []):
        key = env.get(t["key_env"], "")
        if not key:
            raise ValueError(f"team {t['name']!r}: env var {t['key_env']} (subscription key) unset")
        teams.append(Team(name=t["name"], key=key,
                          rate_limit_calls=int(t.get("rate_limit_calls", 60)),
                          rate_limit_period_s=int(t.get("rate_limit_period_s", 60)),
                          quota_calls=int(t.get("quota_calls", 10_000)),
                          token_budget=int(t.get("token_budget", 0))))
    if len({t.key for t in teams}) != len(teams):
        raise ValueError("subscription keys must be unique per team")
    b, sh, cost = raw["backend"], raw.get("shadow", {}), raw.get("cost", {})
    shadow = Shadow(url=resolve(sh.get("url", "")), sample=float(sh.get("sample", 0.0)),
                    paths=tuple(sh.get("paths", Shadow.paths)),
                    timeout_s=float(sh.get("timeout_s", 60.0)))
    if not 0.0 <= shadow.sample <= 1.0:
        raise ValueError("shadow.sample must be in [0, 1]")
    return Policy(primary_url=resolve(b["primary"]), teams=tuple(teams), shadow=shadow,
                  gateway_secret=env.get(b.get("secret_env", "RESOLVER_GATEWAY_SECRET"), ""),
                  cost_per_1k_tokens_usd=float(cost.get("per_1k_tokens_usd", 0.0)),
                  cost_per_call_usd=float(cost.get("per_call_usd", 0.0)),
                  timeout_s=float(b.get("timeout_s", 60.0)))
