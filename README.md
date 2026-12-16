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
| Local-first, two short Azure windows | $0 budget on a 30-day free credit | [001](docs/adr/0001-local-first-two-azure-windows.md), [COSTS](COSTS.md) |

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

Rule extractor (baseline the SLM must beat): 85% reason accuracy on baseline notices, 0% on strike
and terse-code notices.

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
`models/extractor.gguf`) · `docker compose --profile mlops up mlflow` (MLflow UI on :5000).

Extractor fine-tuning (free Colab T4): `make sft`, then [training/extractor](training/extractor).

## API
| Endpoint | Purpose |
|---|---|
| `POST /v1/triage` | Full decision: extraction, P(breach), tier, route; options + citations + explanation on the agent path |
| `POST /v1/score` | Cheap path: P(breach) only |
| `POST /v1/extract` | Notice text → structured fields |
| `POST /v1/feedback` | Coordinator correction/approval → label store (feeds M7) |
| `GET /version` | Model versions (used for shadow comparison in M5) |

## Layout
```
src/resolver/
  sim/        world (lane graph), generator (+drift scenarios), templates, CLI
  extract/    prompt contract, rule baseline, LLM client (llama.cpp/OpenAI-compatible), eval
  data/       shared feature builder, SFT dataset builder
  models/     breach model + calibration, metrics (ECE), MLflow registry, training CLI
  agent/      route optimizer, contract terms, BM25 retriever, knowledge base, explainer, router
  serving/    FastAPI app, queue worker, service factory
  adapters/   blob (local | Azure/Azurite), queue (memory | Service Bus) - MI-ready
training/extractor/   Colab QLoRA script -> GGUF
docs/adr/             architecture decisions
infra/                emulator config; terraform (M4)
```

## Roadmap
- [x] **M0** repo, ADRs, cost guardrails, emulator stack, CI
- [x] **M1** logistics simulator with delayed labels and three drift scenarios
- [x] **M2** calibrated breach model + MLflow registry; extractor eval harness; Colab QLoRA script
- [x] **M3** API, worker, route optimizer, retrieval, explainer, inference logging
- [ ] **M4** Terraform: VNet, internal ACA env, private endpoints, Key Vault, Managed Identity, ACR, AML, GitHub OIDC *(Azure window 1)*
- [ ] **M5** APIM: rate limits, token quotas, shadow mirroring, per-team cost tracking
- [ ] **M6** drift jobs: UNKNOWN rate, embedding MMD, confidence shift, calibration on matured labels
- [ ] **M7** closed loop: drift ∧ enough labels → retrain → eval gate → shadow → promote/rollback
- [ ] **M8** full Azure demo, recordings, cost report *(Azure window 2)*

## Honest limitations
- Data is **simulated** (no public carrier-notice stream exists). Drift is injected by the
  simulator; the README states effect sizes from that simulator, not from production.
- The SLM is trained on Colab, not in CI; its metrics will be added once the GGUF is evaluated
  through the serving path (`resolver-train eval-extractor --backend llm`).
- Carriers, contracts and the customs bulletin are fictional.
