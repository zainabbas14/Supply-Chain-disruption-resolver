# Cost control

**Target: $0 out of pocket.** Funding: Azure free account, USD 200 credit, valid until **~15 Jan
2027** (check Portal → Subscriptions). Verified 2026-12-17: `quotaId = FreeTrial_2014-09-01`,
`spendingLimit = On` (resources stop instead of billing the card), region **Central India**,
4 vCPUs / 3 low-priority vCPUs per region, no quota increases possible. Local dev, CI (GitHub Actions on a public repo), Colab
training and Hugging Face hosting are free.

## Guardrails (non-negotiable)
1. Never click **Upgrade / Move to pay-as-you-go**. That one click is the only way the card is
   charged; without it the subscription is disabled when credit runs out.
2. Budget `rg-budget-200` with email alerts at 25 / 50 / 75%.
3. One resource group per session, tagged `project=disruption-resolver`, `session=<date>`.
4. Every session ends with `terraform destroy` **and** a check that the RG is gone. Nothing
   runs overnight.
5. Banned SKUs: any GPU VM, Azure Firewall, NAT Gateway, Application Gateway, APIM Premium /
   Standard v2, AI Search above Basic, reservations or savings plans.
6. APIM is **Consumption** tier only (ADR-007): billed per call, first 1M calls/month free, so $0
   here. Developer/Basic/v2 bill per hour and are not used. Provisioned only in Window 2.
7. Container Apps on the Consumption plan with `minReplicas=0` and KEDA queue scaling.
8. No ACR: images come from public GHCR (free). Log Analytics capped at 0.5 GB/day.
9. AML compute cluster only when a job is about to run (`enable_aml_compute = true`), min 0 nodes.

## Estimates (fill from the Azure pricing calculator before Window 1, region-specific)
| Resource | SKU | Billing unit | Est. per 4h session | Window |
|---|---|---|---|---|
| Container Apps env + apps | Consumption | vCPU-s / GiB-s | TBD | 1, 2 |
| Storage account | Standard LRS | GB + ops | TBD | 1, 2 |
| Private endpoints (×n) | – | per hour + GB | TBD | 1, 2 |
| Private DNS zones | – | per zone/month (prorated) | TBD | 1, 2 |
| Key Vault | Standard | per 10k ops | TBD | 1, 2 |
| Container Registry | none (public GHCR) | – | $0 | – |
| Service Bus | Standard | base + ops | TBD | 2 |
| AML workspace | – | free; pays for its storage/KV/ACR/compute | TBD | 1, 2 |
| AML compute cluster | CPU, min nodes 0 | per node-hour | TBD | 2 |
| AI Search | Free (no private endpoint) or Basic | per hour | TBD | 2 |
| APIM | Consumption | per call (first 1M/month free) | $0 | 2 |
| Shadow Container App | Consumption, min 0 | vCPU-s / GiB-s (free grant 180k vCPU-s/month) | ~$0 | 2 |
| llama Container Apps (v3 + shadow v2) | Consumption, min 1 during the sitting | 3 vCPU x ~3 h = ~32k vCPU-s, inside the free grant | ~$0 | 2 |

## Actual spend log
| Date | Session | Resources | Duration | Cost (Cost Mgmt) | Credit left | Destroyed? |
|---|---|---|---|---|---|---|
| 2026-12-16 | account created | – | – | $0 | $200 | n/a |
| 2026-12-24 | Window 2 | 68 (+ APIM Consumption, shadow, 2 llama apps; two-phase apply) | ~110 min (14:23-16:15 PKT; 313 APIM calls, 77,653 LLM tokens) | _pending Cost Management (~24 h)_ | _pending_ | ✅ 68 destroyed (2nd run after APIM 412), no rg-dr-* left |
| 2026-12-17 | Window 1, session 1 | 40 (M4 core, no AML compute, no APIM) | ~75 min up (apply 15 min + verify + destroy 26 min) | $0.02 (VNet/private endpoints $0.02, DNS + Key Vault <$0.01) | ~$199.98 | ✅ 40 destroyed, no rg-dr-* left |
