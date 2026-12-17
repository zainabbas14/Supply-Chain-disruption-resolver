# Terraform (M4) - Azure Window 1 runbook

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
If `/health` says `degraded` (the first replica started before the model was uploaded), roll a
new revision: `az containerapp update -g rg-dr-w1 -n ca-dr-api-w1 --revision-suffix r$(date +%H%M)`.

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

### End of EVERY session
```bash
make tf-destroy          # destroys and confirms no rg-dr-* group is left
```
Then log the session in `COSTS.md` (Cost Management shows spend after ~8-24 h).

## Troubleshooting
| Symptom | Fix |
|---|---|
| `403` creating the Key Vault secret | RBAC propagation; run `make tf-plan tf-apply` again |
| Storage/KV `403` from your laptop | your IP changed: update `admin_ips`, plan, apply |
| Container Apps environment fails with a capacity error | set `location = "uaenorth"` (quota verified there too) |
| Destroy stuck on the ACA subnet | the environment releases the subnet slowly; re-run `make tf-destroy` |
| `SubscriptionNotRegistered` | `az provider register -n <namespace>` (all needed ones were registered 2026-12-17) |
