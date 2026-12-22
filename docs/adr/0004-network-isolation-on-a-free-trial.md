# ADR-004: Network isolation within a free-trial budget

**Status:** accepted · **Date:** 2026-12-17

## Context
Target design: "zero-trust" - private endpoints, no secrets, managed identities. Constraints:
Azure free trial (`quotaId FreeTrial`, spending limit on, **4 vCPUs per region, no quota
increases**), $200 credit until ~15 Jan 2027, $0 out of pocket. Region: **Central India**
(all services available; quota verified 2026-12-17).

Several "fully private" options are only available on premium SKUs that would burn the credit in
days (Service Bus Premium, ACR Premium) or need a managed firewall (AML managed VNet with outbound
rules).

## Decision
**Private in Window 1**
- App storage account: shared keys **disabled** (Entra ID only), `default_action = Deny`,
  private endpoint + private DNS zone; only `admin_ips` can reach it from outside (model upload).
- Key Vault: RBAC mode, `default_action = Deny`, private endpoint. The Container App reads
  secrets through a Key Vault reference with its user-assigned identity - no secret in code, env
  files, Terraform state outputs or CI.
- Container Apps environment: VNet-integrated (workload profiles, Consumption only, so no VM
  quota used); egress to storage/Key Vault resolves to private IPs.
- Managed identities everywhere; GitHub Actions uses OIDC federation (no client secret);
  CI roles are scoped to individual resources, not the resource group.

**Not private yet, on purpose**
| Component | Window 1 | Why | Path to private |
|---|---|---|---|
| API ingress | public HTTPS URL | demo access; APIM not provisioned yet | ~~`aca_internal = true` + APIM Developer in VNet~~ superseded by ADR-007: APIM Consumption + gateway secret ($0; Developer bills hourly) |
| AML workspace + its storage/KV | public, Entra ID only | managed VNet with outbound rules needs a paid managed firewall | workspace private endpoint when budget allows |
| Container registry | **public GHCR** instead of ACR | ACR private endpoints require Premium; Basic ACR still costs per day | ACR Premium |
| Service Bus (Window 2) | Standard, `local_auth_enabled = false` | private endpoints require Premium | Service Bus Premium |
| Terraform state | local file | remote state needs storage that survives `destroy` (24/7 cost) | storage backend with lease locking |

## Consequences
+ Sensitive data paths (inference logs, labels, model bundles, secrets) never cross the public
  internet from the app, and nothing authenticates with a shared key or stored secret.
+ Total Window 1 footprint is serverless or per-hour-cheap; everything scales to zero or is
  destroyed the same day.
− Public ingress and public AML control plane are real gaps; they are listed, not hidden.
− `admin_ips` must be updated when the ISP changes your IP (dynamic IPs are common).
