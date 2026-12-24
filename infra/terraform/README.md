# Terraform (M4, APIM in M5) - Azure runbook

Sized for an Azure **free trial** in **Central India** (4 vCPUs/region, no quota increases).
Read [ADR-001](../../docs/adr/0001-local-first-two-azure-windows.md),
[ADR-004](../../docs/adr/0004-network-isolation-on-a-free-trial.md) and [COSTS.md](../../COSTS.md)
before running `apply`.

## What gets created (~35 resources, one resource group)
VNet (`snet-aca` delegated to Container Apps, `snet-pe` for private endpoints, NSGs) · private
DNS zones for blob + vault · app storage (keys disabled, private endpoint, deny-by-default) ·
Key Vault (RBAC, private endpoint) + one generated secret · user-assigned identities for the app
and for GitHub OIDC with resource-scoped roles · Log Analytics (0.5 GB/day cap) · Container Apps
environment (Consumption profile only) + API app (scale 0-1, KV secret reference) · AML workspace
with its own storage/KV/App Insights · optional CPU cluster (min 0 nodes) · optional RG budget.

Nothing here uses a GPU, a firewall, a NAT gateway or a premium SKU.

## One-time setup (WSL)
```bash
# Terraform
wget -O- https://apt.releases.hashicorp.com/gpg | sudo gpg --dearmor -o /usr/share/keyrings/hashicorp.gpg
echo "deb [signed-by=/usr/share/keyrings/hashicorp.gpg] https://apt.releases.hashicorp.com $(lsb_release -cs) main" \
  | sudo tee /etc/apt/sources.list.d/hashicorp.list && sudo apt update && sudo apt install -y terraform
pip install checkov
az login --use-device-code

cd infra/terraform && cp example.tfvars terraform.tfvars
# fill subscription_id (az account show --query id -o tsv), session, admin_ips (curl -s https://api.ipify.org)
# home IPs change: re-check admin_ips at the start of EVERY session
```
After the first CI run on `main`, make the GHCR package public once: GitHub → your profile →
Packages → `supply-chain-disruption-resolver` → Package settings → Change visibility → Public.
(Container Apps then pulls it with no registry credentials and no ACR.)

## Every session
```bash
make tf-check            # fmt, validate, checkov - free, no Azure calls
make tf-init tf-plan     # read the plan: ~35 to add, 0 to change/destroy
make tf-apply            # ~10-15 min (the Container Apps environment is the slow part)
make upload-model        # artifacts/breach_model/bundle.joblib -> private blob
make tf-verify           # /health + /version from Azure
```
If `/health` says `degraded` with `BlobNotFound`, the first replica started before the model was
uploaded (apply starts one). That error is itself proof the app reached private storage with its
managed identity (a network/RBAC problem would be a 403). Roll a new revision, wait until it has
100% traffic, then **deactivate the old one** - in Multiple-revision mode it keeps running (and
billing) at 0% traffic:
```bash
az containerapp update -g rg-dr-w1 -n ca-dr-api-w1 --revision-suffix r$(date +%H%M) -o none
az containerapp revision list -g rg-dr-w1 -n ca-dr-api-w1 \
  --query "[].{name:name, traffic:properties.trafficWeight, health:properties.healthState}" -o table
az containerapp revision deactivate -g rg-dr-w1 -n ca-dr-api-w1 --revision <old-revision> -o none
```

### Evidence to capture (README / interviews)
```bash
URL=$(terraform -chdir=infra/terraform output -raw api_url)
SA=$(terraform -chdir=infra/terraform output -raw storage_account)
resolver-sim replay --data data/raw/drift --api $URL --limit 50          # decisions served from Azure
az storage blob list --auth-mode login --account-name $SA -c resolver --prefix inference/ -o table  # logs in private storage
az containerapp exec -g rg-dr-w1 -n ca-dr-api-w1 --command \
  "python -c \"import socket,os; print(socket.gethostbyname('$SA.blob.core.windows.net'), len(os.environ['CARRIER_API_TOKEN']))\""
# expect 10.40.2.x (private endpoint) and 40 (secret length - never print the value)
az storage account show -n $SA --query "{keys:allowSharedKeyAccess, default:networkRuleSet.defaultAction}"
```

### Window 2 (M8): APIM + shadow + SLM on Container Apps, one sitting of ~3 h
See [ADR-007](../../docs/adr/0007-gateway-apim-consumption.md) and
[ADR-008](../../docs/adr/0008-slm-on-container-apps.md). Planned cost: ~$0 (APIM Consumption's
free 1M calls; Container Apps inside the monthly free vCPU-s grant; private endpoints and DNS a
few cents, as in Window 1).

**Before the sitting (free, local):** `git push` so CI publishes the current image to GHCR (the
llama init container runs `resolver.serving.fetch_model` from it) · `make test tf-check` ·
`models/extractor-v3.gguf` and `-v2.gguf` present · `data/raw/drift` present ·
`terraform.tfvars`: `env = "w2"`, `enable_apim = true`, `enable_shadow = true`, `admin_ips` = today's IP
(`curl -s https://api.ipify.org`) · `az login --tenant <tenant-id>` (browser flow) ·
`az account show` says the free-trial subscription.

| # | Step | Command | Time |
|---|---|---|---|
| 1 | Phase 1: everything but the SLM | `make tf-init tf-plan tf-apply` | ~20 min |
| 2 | Models into private blob | `make upload-model upload-slm` | upload speed: ~2 GB |
| 3 | Phase 2: SLM apps (+ API switches to `llm`) | `make tf-plan tf-apply VARS="-var enable_slm=true"` | ~5-10 min |
| 4 | Verify the wiring | `make tf-verify` → direct 401, APIM without key 401, with key 200 | 2 min |
| 5 | SLM fetched from private blob | `az containerapp logs show -g rg-dr-w2 -n ca-dr-llama-w2 --container fetch-model --type console` → md5 = `md5sum models/extractor-v3.gguf` | 2 min |
| 6 | Demo traffic as two teams | `make azure-demo` (N=150 each) | ~15 min |
| 7 | Showback + shadow verdict from Azure storage, then keep the logs | `make azure-report` → `"valid": true`; `make azure-save` | 3 min |
| 8 | Evidence | screenshots: APIM Analytics by product, the 403/429 lines, `azure-report` output, Container Apps revisions | 10 min |
| 9 | **Destroy** | `make tf-destroy VARS="-var enable_slm=true"` | ~25-30 min |

**Learned in the Window 2 run:** if `fetch-model` exits with 137 in the system log, the init
container's ephemeral storage is too small (it follows its CPU) - it needs >= 0.5 vCPU, as in
`llama.tf`. The init container's console log is gone once it exits; its md5 line is in Log
Analytics: `ContainerAppConsoleLogs_CL | where ContainerName_s == 'fetch-model'`. If destroy stops
with `412 Precondition Failed` on an APIM product, run the same destroy again.

Keep `VARS="-var enable_slm=true"` on every plan/apply/destroy after step 3, or Terraform will
plan to remove the SLM apps. If the llama app sits in `Activating` with init-container restarts,
the GGUF wasn't in blob yet: `az containerapp revision restart` (or `revision list` → restart the
active one). If `azure-report` shows a fallback rate above 5%, the SLM timed out: the report
marks itself invalid instead of comparing against the rule extractor. If phase 2 fails on a cores
quota (the apps total ~4 vCPU: API 0.5, shadow API 0.5, llama 2, shadow llama 1), apply with
`-var enable_shadow=false` and demo the shadow locally (M5).

**Next day:** Cost Management → the session's total →
`RESOLVER_BLOB_BACKEND=local RESOLVER_BLOB_LOCAL_ROOT=.local/w2 resolver-gateway report --source api --measured-cost-usd <total>`
(the measured $/1k-token rate = cost ÷ tokens served, replacing the placeholder) → fill the
COSTS.md row and the README.

### End of EVERY session
```bash
make tf-destroy          # destroys and confirms no rg-dr-* group is left
```
Budget **~25-30 min**: deleting the Container Apps environment alone took 23.5 min in session 1.
Don't interrupt it; if you do (or the Azure CLI token expires), `az account show || az login`
and run it again - state is intact and destroy is idempotent.
Then log the session in `COSTS.md` (Cost Management shows spend after ~8-24 h).

## Troubleshooting
| Symptom | Fix |
|---|---|
| `403` creating the Key Vault secret | RBAC propagation; run `make tf-plan tf-apply` again |
| Storage/KV `403` from your laptop | your IP changed: update `admin_ips`, plan, apply |
| Container Apps environment fails with a capacity error | set `location = "uaenorth"` (quota verified there too) |
| Destroy stuck on the ACA subnet | the environment releases the subnet slowly; re-run `make tf-destroy` |
| `AADSTS530035` (blocked by security defaults) on `az login --use-device-code` | use `az login --tenant <id>`, paste the printed URL into your Windows browser; `sudo apt install wslu` + `BROWSER=wslview` makes it automatic |
| `unable to build authorizer ... AzureCli` | CLI login expired: `az login --use-device-code`, re-run |
| `SubscriptionNotRegistered` | `az provider register -n <namespace>` (all needed ones were registered 2026-12-17) |
