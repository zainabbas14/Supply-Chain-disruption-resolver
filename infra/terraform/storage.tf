# App data: inference logs, feedback/labels, model bundles. Entra ID auth only (no account keys),
# reachable from the VNet via private endpoint and from the admin IP for uploads; everything else denied.
resource "azurerm_storage_account" "app" {
  #checkov:skip=CKV_AZURE_59:Public endpoint stays on but default_action=Deny; only admin_ips get through (needed to upload models from the laptop). VNet traffic uses the private endpoint.
  #checkov:skip=CKV_AZURE_206:LRS on purpose - demo data, ephemeral environment, GRS doubles cost.
  #checkov:skip=CKV2_AZURE_1:Customer-managed keys need a premium Key Vault setup; Microsoft-managed encryption is used.
  #checkov:skip=CKV_AZURE_33:Queue service is not used; queue logging irrelevant.
  #checkov:skip=CKV2_AZURE_41:Shared keys are disabled, so no SAS can be signed; SAS expiry policy is moot.
  name                            = "stdr${var.env}${local.sfx}"
  resource_group_name             = azurerm_resource_group.main.name
  location                        = azurerm_resource_group.main.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  account_kind                    = "StorageV2"
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  allow_nested_items_to_be_public = false
  public_network_access_enabled   = true
  tags                            = local.tags

  network_rules {
    default_action = "Deny"
    bypass         = ["AzureServices"]
    ip_rules       = var.admin_ips
  }

  blob_properties {
    delete_retention_policy {
      days = 7
    }
    container_delete_retention_policy {
      days = 7
    }
  }
}

# Created through the Resource Manager API (storage_account_id), so no data-plane access or
# account keys are needed at apply time.
resource "azurerm_storage_container" "resolver" {
  #checkov:skip=CKV2_AZURE_21:Blob logging for read requests is covered by storage diagnostic settings in Window 2.
  name                  = "resolver"
  storage_account_id    = azurerm_storage_account.app.id
  container_access_type = "private"
}

resource "azurerm_storage_container" "models" {
  #checkov:skip=CKV2_AZURE_21:See above.
  name                  = "models"
  storage_account_id    = azurerm_storage_account.app.id
  container_access_type = "private"
}

resource "azurerm_private_endpoint" "blob" {
  name                = "pe-dr-blob-${var.env}"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  subnet_id           = azurerm_subnet.pe.id
  tags                = local.tags

  private_service_connection {
    name                           = "psc-blob"
    private_connection_resource_id = azurerm_storage_account.app.id
    subresource_names              = ["blob"]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [azurerm_private_dns_zone.zone["blob"].id]
  }
}
