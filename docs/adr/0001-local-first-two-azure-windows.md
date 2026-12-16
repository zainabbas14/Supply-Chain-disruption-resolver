# ADR-001: Local-first development, two short Azure windows

**Status:** accepted · **Date:** 2026-12-16

## Context
The project must cost $0. The only Azure budget is a free account: USD 200 credit valid 30 days
from sign-up (16 Dec 2026 → ~15 Jan 2027). Services in the target design bill by the hour
(APIM Developer, private endpoints, AI Search, AML compute). A new subscription has no GPU quota.

## Decision
1. Everything is built and tested locally first against emulators behind a thin adapter layer
   (`resolver.adapters`): Azurite ↔ Blob Storage, Service Bus emulator ↔ Service Bus,
   sqlite MLflow ↔ AML-hosted MLflow, docker compose ↔ Container Apps, llama.cpp ↔ same image on ACA.
   Swapping is configuration (`RESOLVER_*` env vars), not code.
2. Azure is used in two windows inside the 30 days:
   - **Window 1 (M4):** Terraform core (VNet, ACA env, private endpoints, Key Vault, Managed
     Identity, ACR, AML workspace, GitHub OIDC). Short sessions, destroyed each time.
   - **Window 2 (M8):** full stack incl. APIM, end-to-end drift demo, recordings, destroy.
3. Never upgrade the subscription to pay-as-you-go. Budget alerts at 25/50/75%.
4. SLM training stays on free Colab T4; AML pipelines run evaluation/registration on CPU.

## Consequences
+ $0 card exposure; daily work needs no cloud. CI runs the whole M1–M3 path on every push.
+ Hard Azure problems (private DNS, RBAC) surface in Window 1 while there's credit to debug.
− Emulators aren't perfect (Service Bus emulator has quotas, no AAD auth) — Window 1 must test
  the Managed Identity paths explicitly.
− If M5–M7 slip past day 30, the final Azure demo is lost; Window 1 evidence remains.
