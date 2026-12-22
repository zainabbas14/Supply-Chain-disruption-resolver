# ADR-007: API gateway - APIM Consumption, mirrored locally, token budgets in the API

**Status:** accepted · **Date:** 2026-12-22

## Context
M5 needs per-team rate limits, LLM token quotas, mirroring of live traffic to a shadow revision
and per-team cost tracking, in front of the API on Container Apps. Constraints: $0 (free trial,
never pay-as-you-go), and Azure API Management has no local emulator; its self-hosted gateway
needs a paid tier.

## What the tiers allow (Microsoft Learn policy reference, checked 2026-12-22)
| Policy | Consumption | Developer / Basic / v2 |
|---|---|---|
| `rate-limit`, `quota` (per subscription) | yes | yes |
| `rate-limit-by-key`, `quota-by-key` | **no** | yes |
| `llm-token-limit`, `llm-emit-token-metric` | **no** | yes |
| `send-one-way-request`, `set-header`, `set-variable` | yes | yes |

Consumption bills per call with the first 1M calls/month free; every other tier bills per hour.
Consumption has no VNet integration, and its built-in cache isn't available (no shared counters
without paying for Redis).

## Decision
1. **APIM Consumption** (`infra/terraform/apim.tf`, `enable_apim`). Each team is a *product*
   with one *subscription*. Per-subscription `rate-limit` and `quota` are the team limits, so the
   `-by-key` policies aren't needed.
2. **LLM token budgets are enforced by the API** (`serving/metering.py`), not the gateway. The
   gateway stamps `x-team` and `x-team-token-budget`; the API checks the budget before each call,
   charges the actual tokens after it, returns 403 once exhausted, and reports `x-llm-tokens` /
   `x-tokens-remaining`. This is where the tokens are spent: SLM calls go API → llama inside the
   environment and never pass the gateway, and Consumption has no `llm-token-limit` anyway.
3. **The API proves its traffic came through the gateway** with a shared secret header
   (`x-gateway-secret`; Key Vault → Container App secret on one side, APIM named value on the
   other). The API stays publicly addressable because Consumption can't reach a VNet-internal
   environment. Clients can't spoof team, budget, shadow flag or secret: the gateway deletes
   client copies before the team policy sets them.
4. **Shadow mirroring** sends a sample (default 25%) of the POSTs *production served (2xx)* on
   `/v1/triage` and `/v1/extract` to a shadow app, fire-and-forget (`<send-one-way-request>` in
   the outbound section). The shadow logs to `shadow/`, never to the `inference/` dataset M6
   monitors, and its tokens aren't charged to the team. `resolver-gateway report` pairs shadow
   and production decisions per notice (reason, risk tier and route agreement, and the top
   disagreements).
5. **Showback per team** comes from usage logs: the gateway's log locally (it includes edge
   rejections: 401, 429 and call-quota 403), and the API's own `usage/` log in both
   environments (tokens and budget 403s). Cost = tokens × a per-1k-token rate. That rate is a
   placeholder until M8 measures it (llama app cost ÷ tokens served); inside the free grants the
   real bill is $0.
6. **Local parity.** `resolver-gateway` (compose profile `gateway`) implements exactly the
   Consumption subset above, configured by `infra/gateway/policy.toml`. A test fails if the team
   limits there and in `apim.tf` drift apart.

## Consequences
+ $0: Consumption's free 1M calls; the shadow app scales to zero.
+ Same behaviour, same numbers, locally and in Azure; the gateway runs in CI (`gateway-sim`).
+ Token budgets are exact for the component that spends tokens and work identically behind
  either gateway.
− The token counter is in-process: correct with `max_replicas = 1`. More replicas need a shared
  counter (Redis, or blob with ETags).
− Check-then-charge can overshoot a budget by one request's tokens (as `llm-token-limit` does
  with `estimate-prompt-tokens=false`).
− A public API guarded by a header secret is weaker than network isolation. The upgrade path is
  a v2 tier with VNet integration plus `llm-token-limit` if the LLM calls move behind the gateway.
  That's a paid tier, so it's out of scope for this project.
− Mirroring doubles extraction cost for the sampled share; the sample rate is the cost knob.
