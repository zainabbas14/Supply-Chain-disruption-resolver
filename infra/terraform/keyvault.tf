resource "azurerm_key_vault" "main" {
  #checkov:skip=CKV_AZURE_110:Purge protection would block destroy+recreate within the retention window; environments are torn down daily (ADR-001).
  #checkov:skip=CKV_AZURE_42:Same as above - soft delete is on (7 days), purge protection off on purpose.
  #checkov:skip=CKV_AZURE_189:Public endpoint stays on with default_action=Deny; only admin_ips (to seed secrets) and the private endpoint get through.
  name                          = "kv-dr-${var.env}-${local.sfx}"
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  tenant_id                     = data.azurerm_client_config.current.tenant_id
  sku_name                      = "standard"
  enable_rbac_authorization     = true
  purge_protection_enabled      = false
  soft_delete_retention_days    = 7
  public_network_access_enabled = true
  tags                          = local.tags

  network_acls {
    default_action = "Deny"
    bypass         = "AzureServices"
    ip_rules       = [for ip in var.admin_ips : "${ip}/32"]
  }
}

resource "azurerm_private_endpoint" "vault" {
  name                = "pe-dr-kv-${var.env}"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  subnet_id           = azurerm_subnet.pe.id
  tags                = local.tags

  private_service_connection {
    name                           = "psc-vault"
    private_connection_resource_id = azurerm_key_vault.main.id
    subresource_names              = ["vault"]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [azurerm_private_dns_zone.zone["vault"].id]
  }
}

# RBAC assignments take a while to propagate; writing a secret right after the grant can 403.
resource "time_sleep" "kv_rbac" {
  create_duration = "60s"
  depends_on      = [azurerm_role_assignment.me_kv_secrets_officer]
}

# Stand-in for a real carrier API credential. The point is the pattern: generated here, stored in
# Key Vault, read by the Container App through its managed identity - never in code, env files or CI.
resource "random_password" "carrier_api_token" {
  length  = 40
  special = false
}

resource "azurerm_key_vault_secret" "carrier_api_token" {
  name            = "carrier-api-token"
  value           = random_password.carrier_api_token.result
  key_vault_id    = azurerm_key_vault.main.id
  content_type    = "text/plain"
  expiration_date = timeadd(timestamp(), "720h")
  tags            = local.tags
  depends_on      = [time_sleep.kv_rbac]

  lifecycle {
    ignore_changes = [expiration_date]
  }
}
