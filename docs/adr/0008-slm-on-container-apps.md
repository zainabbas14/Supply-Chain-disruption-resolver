# ADR-008: Serving the fine-tuned SLM on Container Apps (Window 2)

**Status:** accepted · **Date:** 2026-12-23

## Context
The extractor is a 1.5B-parameter model, Q4_K_M GGUF (~1 GB), served by llama.cpp on CPU. It is
promoted v3, with the rejected v2 as the shadow (ADR-006, ADR-007). Constraints: free trial ($0, no
GPU quota, 4 vCPUs/region for VMs), storage with shared keys disabled and public access denied, no
paid registry. Locally (compose) the two llama servers measured ~3.3 s and ~4.1 s p50 per notice
on 2 threads each, and showed that a starved shadow silently falls back to rules (M5).

## Decision
1. **llama.cpp as its own Container App per model** (`infra/terraform/llama.tf`): the public
   `ghcr.io/ggml-org/llama.cpp:server` image, Consumption profile, **internal ingress only**.
   The API calls `http://ca-dr-llama-<env>/v1` inside the environment. It's the same
   OpenAI-compatible client and grammar-constrained JSON as locally; nothing in the app changes.
2. **The model never leaves private storage.** An init container (the API image, same
   user-assigned identity) streams the GGUF from the private `models` container over the private
   endpoint into an EmptyDir volume, atomically, and logs its md5 for comparison with the local
   file. There's no Azure Files share (that needs account keys, which are disabled), no model in
   an image, and no public download.
3. **Sizing:** primary 1.75 vCPU / 3.5 GiB + 0.25 / 0.5 GiB init = 2 vCPU / 4 GiB, 2 threads;
   shadow half that, 1 thread. `min_replicas = 1` for the demo, because a cold start re-fetches
   1 GB. The API's SLM timeout is 60 s and the shadow's 120 s. The M5 report rejects the shadow
   comparison if fallbacks exceed 5%, so an under-sized shadow shows up as invalid rather than as
   disagreement.
4. **Two-phase apply:** phase 1 builds everything but the SLM apps; `make upload-model upload-slm`;
   phase 2 adds them with `-var enable_slm=true`. That way the init containers never start
   before their blob exists.
5. **Showback gets a measured rate:** the session's Cost Management total ÷ the LLM tokens served
   (`resolver-gateway report --measured-cost-usd`) replaces the placeholder $/1k-token.

## Consequences
+ $0 within the free grants. The same container, prompt contract and model files as compose,
  so local results transfer.
+ A clear security story: private blob → managed identity → private endpoint → internal-only
  inference, behind APIM with per-team limits.
− CPU inference is seconds per notice: fine for an async triage path (ADR-002), not for
  interactive UIs. The upgrade is serverless GPU on Container Apps, which needs quota a free
  trial doesn't have.
− `min_replicas = 1` costs while idle, which is why the SLM apps exist only during the sitting
  and are destroyed with everything else.
− Cold start = fetch 1 GB plus load. Scaling beyond one replica would want the GGUF cached
  (Azure Files with identity-based access, or baked into a private image), both out of scope.

## Addendum (2026-12-24): measured in Window 2
- Works as designed: md5 of the fetched GGUF matched the local file for both apps (~9.5 s/GB over
  the private endpoint); the API answered through APIM with `llm:extractor`; p50 3.0 s per notice
  (primary, 2 threads), 4.7 s (shadow, 1 thread); 0% SLM fallbacks on either side.
- Sizing correction: the init container must have >= 0.5 vCPU. Container Apps ties a container's
  ephemeral storage to its CPU (0.25 vCPU -> 1 GiB); at 0.25 the fetch was killed (exit 137).
  As run: primary 1.75/3.5 GiB + init 0.5/1 GiB; shadow 1.0/2 GiB + init 0.5/1 GiB.
- Teardown: APIM products can return 412 when deleted alongside their subscriptions; a second
  `terraform destroy` finishes cleanly (runbook).
