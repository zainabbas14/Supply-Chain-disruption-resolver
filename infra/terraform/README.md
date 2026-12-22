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

### Window 2 additions (M5 gateway, ADR-007)
In `terraform.tfvars`: `enable_apim = true` and `enable_shadow = true` (APIM Consumption in
`apim_location`, South India by default; first 1M calls/month free). Then:
```bash
GW=$(terraform -chdir=infra/terraform output -raw apim_gateway_url)
KEY=$(terraform -chdir=infra/terraform output -json apim_subscription_keys | jq -r '."ops-emea"')
curl -s -o /dev/null -w "%{http_code}\n" -X POST $(terraform -chdir=infra/terraform output -raw api_url)/v1/triage  # 401: API refuses non-gateway calls
curl -s -o /dev/null -w "%{http_code}\n" -X POST $GW/v1/triage   # 401: no subscription key
resolver-sim replay --data data/raw/drift --api $GW --key $KEY --limit 100   # served via APIM
# burst past ops-apac's 20/min -> 429s; analytics past 30k tokens/day -> 403s (with the SLM on)
```
APIM shows calls per product under Analytics. Token showback comes from the API's own log
(`usage/` in the private storage account): `resolver-gateway report --source api`.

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
