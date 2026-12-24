# Disruption Resolver

**Drift-aware logistics triage: a fine-tuned SLM reads messy carrier/customs notices, a calibrated
model predicts SLA breaches, and a deterministic agent proposes cited, costed mitigations for a
human to approve. When port strikes, new customs codes or carrier format changes hit, monitoring
catches the drift and retraining closes the loop.** Built local-first and Azure-ready
(Container Apps, AML, Service Bus, APIM, private networking) on a $0 budget.

> Status: **M0–M3 done** (simulator, models, serving, agent, CI). M4–M8 in progress — see roadmap.

```mermaid
flowchart LR
  N[Carrier / customs / IoT notices] --> Q[(Service Bus)]
  Q --> W[Worker / API<br/>Container Apps]
  W --> X[Extractor<br/>SLM via llama.cpp<br/>rule fallback]
  X --> F[Features<br/>shared train/serve]
  F --> B[Breach model<br/>LightGBM + isotonic]
  B -->|low| L[log only]
  B -->|medium| M[monitor]
  B -->|high / unreadable+valuable| A[Agent]
  A --> R[Route optimizer<br/>lane graph + contract terms]
  A --> S[Retriever<br/>BM25 / AI Search]
  R & S --> E[Explainer] --> H{{Coordinator approval}}
  H -->|feedback| LB[(Label store)]
  W --> IL[(Inference log)]
  IL & LB --> D[Drift monitor M6] --> T[Retrain + eval gate M7] --> REG[(MLflow registry)]
  REG --> W
```

## Why this design
| Decision | Why | ADR |
|---|---|---|
| SLM only **extracts**; LightGBM predicts breach | Different problems, different labels. Calibrated P(breach) drives thresholds and penalty math | [002](docs/adr/0002-slm-extractor-plus-tabular-breach-model.md) |
| Agent ranks options **deterministically**; LLM only explains | No invented ports or contract terms; every number is cited and unit-tested against the docs | [003](docs/adr/0003-deterministic-rerouting.md) |
| Breach model trains on **extractor output**, not ground truth | No train/serve skew: it sees the same noisy fields it gets in production | – |
| Labels **mature late** (arrival time) | Real logistics: you act days before you know. Drift checks must respect label latency | – |
| Promote only on a significant improvement; extractor is the fast lever | Breach-model gains need late labels; early "improvements" were noise | [006](docs/adr/0006-retraining-two-levers.md) |
| Drift detected without labels; labels only gate retraining | Outcomes arrive late and the first ones are biased | [005](docs/adr/0005-drift-monitoring-and-retrain-trigger.md) |
| Local-first, two short Azure windows | $0 budget on a 30-day free credit | [001](docs/adr/0001-local-first-two-azure-windows.md), [COSTS](COSTS.md) |
| Private where it protects data, documented where it doesn't (yet) | Free trial can't afford Premium SKUs; gaps are listed, not hidden | [004](docs/adr/0004-network-isolation-on-a-free-trial.md) |

## Results so far (simulated data, reproducible with `make data train`)
Breach model, temporal holdout (baseline period): **ROC-AUC 0.958, PR-AUC 0.874, ECE 0.016**.

Same model on the 20-day drift window (strike at Rotterdam + CH7 customs code + carrier switching
to terse EDI codes):

| Slice | n | Actual breach rate | Mean predicted | ECE |
|---|---|---|---|---|
| baseline traffic | 2,191 | 0.33 | 0.34 | 0.017 |
| carrier format change | 413 | 0.26 | 0.20 | 0.064 |
| new customs code CH7 | 69 | 0.87 | 0.75 | 0.115 |
| **port strike** | 317 | **0.65** | **0.46** | **0.193** |

Ranking (AUC) holds up, but **calibration collapses where the world changed**. The model
underestimates strike risk by ~19 points, because carriers' strike estimates are optimistic and
the extractor can't read the new vocabulary. Label-free early warning: the rule extractor's UNKNOWN
rate on live traffic goes from ~14% to ~40% within days of drift onset (1,500-notice HTTP replay,
p50 latency 21 ms). These are the signals M6 monitors.

### Extractor: fine-tuned SLM vs rule baseline
Qwen2.5-1.5B-Instruct, QLoRA on a free Colab T4 (~17 min), served as a 940 MB Q4_K_M GGUF by
llama.cpp on CPU. Held-out notices only (separately simulated, seed 11); reason-code accuracy:

| Slice | n | Rules | SLM |
|---|---|---|---|
| baseline (training distribution) | 216 | 86.6% | **100%** |
| carrier switches to terse codes | 45 | 0% | **71%** |
| port strike (unseen vocabulary) | 32 | 0% | 38% |
| new customs code CH7 (unseen) | 7 | 29% | 100%* |

Grammar-constrained decoding: **0% JSON parse failures**. p95 latency ~3 s on 4 CPU threads, so
the SLM runs on the async queue path (ADR-002). *n=7; CH7 *hold code* copied correctly only 55%.

**The finding that changed the design:** the SLM never answers `UNKNOWN`, even when it is wrong
(0% vs the rules' 100% on strikes). It guesses `ROLLOVER` for 17 of 40 strike notices, and its
whole-sequence confidence barely moves (1.00 → 0.99). The planned label-free drift signal
(UNKNOWN rate) goes blind the moment the model ships. What works instead:

| Label-free signal | baseline | terse codes | CH7 | strike |
|---|---|---|---|---|
| SLM vs shadow-rules disagreement | **9%** | **100%** | **68%** | **100%** |
| Reason-token confidence (mean) | **1.000** | **0.935** | – | **0.654** |

So the rule extractor now runs in shadow next to the SLM and every decision logs
`shadow_disagrees`; confidence was changed to score only the `reason_code` tokens. Both feed M6.

### Drift monitoring (M6): caught on day 2, without waiting for labels
4,548 notices replayed through the real triage service: 5 reference days, then a Rotterdam port
strike, a new customs code (CH7) and a carrier switching to terse EDI codes, starting 3 Nov.
One drift report per day ([ADR-005](docs/adr/0005-drift-monitoring-and-retrain-trigger.md)):

![drift timeline](docs/img/drift_timeline.png)

| Day | Drifted share of traffic | Decision | Why |
|---|---|---|---|
| 31 Oct - 4 Nov | 0-7% | `ok` | no signal moved |
| **5 Nov** | 7% | `investigate` | UNKNOWN rate + low-confidence rate rising |
| **10 Nov** | 21% | `collect_labels` | 3 label-free alerts, only 152 labels from suspect traffic |
| **13 Nov** | 23% | `retrain` | drift confirmed and 219 suspect-traffic labels (M7 trigger) |

What the simulation taught (each one changed the code):
- **Labels are late and biased.** A week into the strike, 6 of 317 strike shipments had a known
  outcome. The 19-point under-prediction was only measurable ~3 months later: the first labels to
  mature come from short voyages the model already gets right.
- **Aggregate calibration hides it** (overall gap within ±0.06 throughout) → calibration is
  checked per slice.
- **Raw-text MMD flags ID churn** (p=0.005 on days with zero drift) → digits are masked first.
- **"Enough labels" must mean labels from the drifted traffic** - 817 new labels a week in were
  almost all normal shipments → only suspect decisions count toward the retrain trigger.

`make monitor-sim` reproduces it; `resolver-monitor run` evaluates a window of a real log store.

### Retraining (M7): don't promote on noise, and know which lever is fast
After M6's `retrain` signal, the pipeline retrains weekly and promotes only on evidence
([ADR-006](docs/adr/0006-retraining-two-levers.md)):

| As of | Outcome | Evidence |
|---|---|---|
| 13 Nov · 20 Nov · 27 Nov · 4 Dec | **held champion** | Brier difference 95% CI includes 0; 2,522 → 759 outcomes still pending |
| 15 Dec | **promoted** | Brier −0.023, 95% CI [−0.036, −0.011]; UNKNOWN-slice gap +0.155 → +0.104 |

The surprise: **retraining the breach model early doesn't help - even with perfect extraction**
(tested by replaying the same traffic with ground-truth extraction). Outcomes for the drifted
shipments arrive last, so label latency, not feature quality, limits the model for ~6 weeks.
The fast lever is the extractor: coordinators review suspect notices → SFT v2 (+ `UNKNOWN`
abstention examples) → a correctly read `LABOR_STRIKE` triggers the deterministic strike
playbook immediately.

**Extractor retrain (measured, Colab T4), judged by a gate written before the final model:**

| | v1 | v2 (drift + abstention data) | v3 (+ class-balanced long tail) |
|---|---|---|---|
| held-out drift accuracy | 77% | 93% | **95%** |
| `UNKNOWN` on unseen junk | 5% | 85% | **95%** |
| fresh-baseline accuracy | 99.8% | 98.1% | **99.8%** |
| ROLLOVER recall | 100% | **89%** | 99% |
| gate | champion | **rejected** | **promoted** |

v2's 93% hid a class losing recall (ROLLOVER read as PORT_CONGESTION on rare phrasings) - the same
lesson as M6's sliced calibration, so the gate checks **per-class recall** on a baseline suite
from an unseen simulator seed ([ADR-006 addendum](docs/adr/0006-retraining-two-levers.md)).

Bugs the simulation exposed in my first version, each fixed and tested: a "lower Brier wins" gate
that flip-flopped on noise (→ paired bootstrap), holdouts split by notice arrival instead of label
arrival (→ empty holdouts), and a global time split that put every production row into the
calibration/test tail so up-weighting did nothing (→ per-source split).

`make retrain-sim` reproduces the table; `resolver-retrain status | promote | rollback` manage
the MLflow `@champion` / `@challenger` / `@previous_champion` aliases.

### Gateway (M5): rate limits, token budgets, shadow traffic - same rules locally and in APIM
A local gateway (`resolver-gateway`, compose profile `gateway`) implements exactly what Azure API
Management's **Consumption** tier can enforce, configured by one policy file that
`infra/terraform/apim.tf` renders into APIM products, subscriptions and policies
([ADR-007](docs/adr/0007-gateway-apim-consumption.md)). `make gateway-sim` (in-process, $0, also
in CI) drives three teams through it:

| team | calls | served | 429 rate limit | 403 token budget | LLM tokens | mirrored to shadow |
|---|---|---|---|---|---|---|
| ops-emea (steady) | 150 | 150 | 0 | 0 | 38,025 | 23 |
| ops-apac (12-second burst, 20/min) | 150 | 122 | **28** | 0 | 30,814 | 38 |
| analytics (30k tokens/day) | 150 | 120 | 0 | **30** | 30,238 | 29 |
| no / wrong key | 1 | 0 | 401 | - | - | - |

Design points: APIM Consumption has no `llm-token-limit`, and SLM calls never cross the gateway
anyway (API → llama), so **token budgets are enforced in the API**, keyed by the team the gateway
stamps. The API rejects traffic that lacks the gateway's secret, because Consumption can't reach
a private network. Clients can't spoof their team or budget. Only traffic production *served* is
mirrored to the shadow; shadow decisions go to `shadow/`, never to the dataset M6 monitors, and
`resolver-gateway report` pairs them with production per notice. Offline both sides run the rule
extractor, so token counts are estimated (~4 chars/token) and agreement is trivially 100%. With
`make up-gateway`, SLM v3 serves and v2 shadows, using real tokens.

**Live (compose, real tokens, SLM v3 serving, rejected v2 as the shadow):** ops-emea 150/150
served (46,544 tokens); analytics was cut off after 97 calls at 30,147 tokens (53 × 403,
budget 30,000). The shadow comparison covered 56 distinct notices with no SLM fallbacks:
reason agreement 98.2%, risk tier and route 100%. The single disagreement is v2 reading a
PORT_CONGESTION notice as ROLLOVER, the same class pair the extractor gate rejected v2 for.
p50 latency was 3.3 s for the primary and 4.1 s for the shadow, which nobody waits on.

**The first live shadow report was wrong, and the report now catches it:** two llama servers
competed for the same CPU, the shadow's SLM calls hit the 20 s timeout, and it silently fell back
to the rule extractor. The report said "v3 vs `rules-1.0`, 85% agreement": it had measured a
broken shadow, not v2. The primary was hit too, and its timed-out calls charged 0 tokens. Fix:
the report counts SLM fallbacks per side, excludes them, and marks the comparison **invalid**
above 5%. The shadow gets a 120 s timeout and the CPU is split between the servers. The rerun
above was on a clean store; the report had also refused a run mixed with the first run's logs.

### Azure window 2 (2026-12-24): APIM + shadow + SLM v3/v2 on Container Apps, then destroyed
68 resources in two phases (everything, then the SLM apps once their models were in private blob),
~1 h 50 min from first apply to `Destroy complete`. Evidence:

| Check | Result |
|---|---|
| Direct call to the API (no gateway) / APIM without key / APIM with a team key | **401 / 401 / 200**, `"extractor":"llm:extractor"` |
| GGUF fetched by the init container from **private** blob via managed identity | md5 `ccd3e389…` = local v3, `a5c7aad2…` = local v2; ~9.5 s per GB |
| ops-emea: 150 drift notices through APIM → API → SLM v3 (CPU, internal ingress) | **150/150 served**, p50 3.0 s |
| analytics: 30k-token budget | **94 served, then 43 × 403** at 30,169 tokens |
| APIM rate limit (60/min) when the instant 403s bunched up | **13 × 429**, never reached the API |
| APIM metrics by gateway response code | 200: 252 · 403: 43 · 429: 13 · 401: 4 - matching the API's own usage log |
| Shadow v3 vs v2 via `<send-one-way-request>` | **`valid: true`**, 47 pairs, 0 fallbacks, 100% agreement (p50 3.0 s vs 4.7 s) |

![APIM requests by gateway response code: 200 / 403 / 429 / 401](docs/img/w2/apim-response-codes.jpeg)

<details><summary>More Window 2 evidence</summary>

![llama.cpp Container App serving SLM v3](docs/img/w2/llama-revision.png)
![Resource group during the demo](docs/img/w2/rg-overview.png)

</details>

Shadow agreement was 100% here and 98.2% locally (1 disagreement in 56). v2's known weakness,
ROLLOVER, is rare in drift traffic, so a few dozen mirrored notices may not see it: the offline
gate on 80 notices per class is what caught it, and that's why both exist.

**What the cloud found that compose didn't:** the init container was killed (exit 137) four times
in 3 seconds. A container's ephemeral storage is tied to its CPU: 0.25 vCPU gets 1 GiB, which a
~1 GB GGUF plus the image's own files doesn't fit. Fix: 0.5 vCPU for the init container (2 GiB),
diagnosed with `az containerapp show … initContainers[0].resources`. Teardown needed a second
`destroy`: two APIM products returned 412 while their subscriptions were being deleted in parallel.

### Azure window 1 (2026-12-17): deployed, verified, destroyed
40 resources applied from Terraform in Central India on a free-trial subscription, verified, and
torn down the same day (`Destroy complete! Resources: 40 destroyed`). Evidence:

| Check | Result |
|---|---|
| API on Container Apps loads the model from **private** blob via managed identity | `{"status":"ok"}`, `breach-20261216143538` |
| Drift notices replayed against the Azure endpoint | `replayed ok=50 failed=0` |
| Storage blob DNS **inside the VNet** | `10.40.2.4` (private endpoint) |
| Key Vault secret reaches the container via managed identity (value never printed) | length `40` |
| Storage account hardening | `allowSharedKeyAccess: false`, `defaultAction: Deny` |

**Bug the cloud found that local tests didn't:** the Azure append-blob logger recreated the blob
on every write - 50 decisions left 1 log line. `create_append_blob()` replaces existing blobs;
the local filesystem store never could. Fixed with a conditional create (`If-None-Match: *`),
a regression test, and logging failures now warn instead of being silently swallowed.

## Quickstart (WSL2 / Linux)
```bash
python -m venv .venv && source .venv/bin/activate
make install            # editable install + dev extras
make test               # unit/integration tests, no network or docker needed
make data train         # simulate 80 days, train + register breach-model@champion in MLflow
make serve              # API on :8000  ->  http://localhost:8000/docs
resolver-sim replay --data data/raw/drift --limit 300   # push drift traffic through it
```
Compose (Azure stand-ins): `make up` (Azurite + API) · `make up-bus` (+ Service Bus emulator +
worker; set `ACCEPT_EULA=Y` and `SQL_PASSWORD` in `.env`) · `make up-slm` (+ llama.cpp serving
`models/extractor.gguf`) · `make up-gateway` (+ gateway on :8088 and a shadow revision serving
`models/extractor-shadow.gguf`) · `docker compose --profile mlops up mlflow` (MLflow UI on :5000).

Extractor fine-tuning (free Colab T4): `make sft`, then [training/extractor](training/extractor).

## API
| Endpoint | Purpose |
|---|---|
| `POST /v1/triage` | Full decision: extraction, P(breach), tier, route; options + citations + explanation on the agent path |
| `POST /v1/score` | Cheap path: P(breach) only |
| `POST /v1/extract` | Notice text → structured fields |
| `POST /v1/feedback` | Coordinator correction/approval → label store (feeds M7) |
| `GET /version` | Model versions |

Through the gateway (`:8088` locally, APIM `/resolver` in Azure) every call needs
`Ocp-Apim-Subscription-Key`; responses carry `x-request-id`, `x-ratelimit-remaining`,
`x-quota-remaining`, `x-llm-tokens` and `x-tokens-remaining`.

## Layout
```
src/resolver/
  sim/        world (lane graph), generator (+drift scenarios), templates, CLI
  extract/    prompt contract, rule baseline, LLM client (llama.cpp/OpenAI-compatible), eval
  data/       shared feature builder, SFT dataset builder
  models/     breach model + calibration, metrics (ECE), MLflow registry, training CLI
  agent/      route optimizer, contract terms, BM25 retriever, knowledge base, explainer, router
  serving/    FastAPI app, per-team token metering, queue worker, service factory
  gateway/    APIM stand-in: keys, rate limit, quota, shadow mirroring, showback report
  monitoring/ drift signals, policy, simulation   retrain/  breach + extractor retraining, gates
  adapters/   blob (local | Azure/Azurite), queue (memory | Service Bus) - MI-ready
training/extractor/   Colab QLoRA script -> GGUF
docs/adr/             architecture decisions
infra/                emulator config; gateway policy (M5); terraform (M4, APIM in M5)
```

## Roadmap
- [x] **M0** repo, ADRs, cost guardrails, emulator stack, CI
- [x] **M1** logistics simulator with delayed labels and three drift scenarios
- [x] **M2** calibrated breach model + MLflow registry; extractor eval harness; Colab QLoRA script
- [x] **M3** API, worker, route optimizer, retrieval, explainer, inference logging
- [x] **M4** Terraform (validate, tflint, Checkov 78/0) applied in Azure window 1: VNet, ACA env, private endpoints, Key Vault, managed identities, AML, GitHub OIDC - verified and destroyed - [runbook](infra/terraform/README.md), [ADR-004](docs/adr/0004-network-isolation-on-a-free-trial.md)
- [x] **M5** gateway: per-team rate limits + call quotas, LLM token budgets, shadow mirroring, showback - local gateway ≡ APIM Consumption policies in Terraform ([ADR-007](docs/adr/0007-gateway-apim-consumption.md))
- [x] **M2.1** SLM fine-tuned + evaluated through the serving path; shadow-rules disagreement signal
- [x] **M6** drift monitoring: label-free signals + sliced calibration on matured labels → `ok / investigate / collect_labels / retrain` ([ADR-005](docs/adr/0005-drift-monitoring-and-retrain-trigger.md))
- [x] **M7** retraining: label-time split, bootstrap-significant gate, shadow guard, MLflow promote/rollback; extractor SFT v2 → v3 with abstention, behind a per-class extractor gate ([ADR-006](docs/adr/0006-retraining-two-levers.md))
- [x] **M8** full Azure demo: APIM + shadow + SLM v3/v2 on Container Apps, destroyed same day ([results](#azure-window-2-2026-12-24-apim--shadow--slm-v3v2-on-container-apps-then-destroyed), [ADR-008](docs/adr/0008-slm-on-container-apps.md)) - measured cost and showback rate pending Cost Management

## Honest limitations
- Data is **simulated** (no public carrier-notice stream exists). Drift is injected by the
  simulator; the README states effect sizes from that simulator, not from production.
- The SLM is trained on Colab, not in CI (no GPU); CI tests the LLM client against a mocked
  OpenAI-compatible endpoint. Coordinator review is simulated with simulator ground truth.
- The fresh baseline suite and the v3 long-tail examples come from the same simulator templates,
  so 99.8% means "every known phrasing, any values" - real notices would bring phrasings no
  template has. One training run per model: run-to-run variance is not measured.
- Token budgets are counted in-process (correct at one replica, which is this project's max);
  the showback $/token rate is a placeholder until M8 measures it.
- Carriers, contracts and the customs bulletin are fictional.
