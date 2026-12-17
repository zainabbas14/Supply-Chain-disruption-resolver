# Azure ML: model registry + pipelines (M7). The workspace itself is free; it pays for its storage,
# Key Vault and Application Insights. It gets its *own* storage/KV because AML's default datastores
# still expect account-key access, which the app storage account deliberately disables.

resource "azurerm_application_insights" "aml" {
  count               = var.enable_aml ? 1 : 0
  name                = "appi-dr-aml-${var.env}"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  workspace_id        = azurerm_log_analytics_workspace.main.id
  application_type    = "web"
  tags                = local.tags
}

resource "azurerm_storage_account" "aml" {
  #checkov:skip=CKV_AZURE_59:AML workspace runs with public network access in Window 1 (ADR-004); no app data lives here.
  #checkov:skip=CKV_AZURE_206:LRS on purpose (cost).
  #checkov:skip=CKV2_AZURE_1:Microsoft-managed keys (cost).
  #checkov:skip=CKV_AZURE_33:Queue service unused.
  #checkov:skip=CKV2_AZURE_40:AML default datastores require shared key access.
  #checkov:skip=CKV2_AZURE_41:SAS policy not configured for the AML-managed account.
  #checkov:skip=CKV2_AZURE_33:No private endpoint for AML storage in Window 1 (ADR-004).
  #checkov:skip=CKV_AZURE_35:Default allow is required while the AML workspace is public (ADR-004).
  count                           = var.enable_aml ? 1 : 0
  name                            = "stdraml${var.env}${local.sfx}"
  resource_group_name             = azurerm_resource_group.main.name
  location                        = azurerm_resource_group.main.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  allow_nested_items_to_be_public = false
  tags                            = local.tags

  blob_properties {
    delete_retention_policy {
      days = 7
    }
  }
}

resource "azurerm_key_vault" "aml" {
  #checkov:skip=CKV_AZURE_110:Purge protection off for daily destroy (ADR-001).
  #checkov:skip=CKV_AZURE_42:Same as above.
  #checkov:skip=CKV_AZURE_109:AML workspace is public in Window 1 (ADR-004); this vault holds only AML-managed connection metadata.
  #checkov:skip=CKV_AZURE_189:Same as above.
  #checkov:skip=CKV2_AZURE_32:No private endpoint for the AML vault in Window 1 (ADR-004).
  count                      = var.enable_aml ? 1 : 0
  name                       = "kv-draml-${var.env}-${local.sfx}"
  location                   = azurerm_resource_group.main.location
  resource_group_name        = azurerm_resource_group.main.name
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  enable_rbac_authorization  = true
  purge_protection_enabled   = false
  soft_delete_retention_days = 7
  tags                       = local.tags
}

resource "azurerm_machine_learning_workspace" "main" {
  #checkov:skip=CKV_AZURE_144:Public network access in Window 1 (ADR-004); managed-VNet isolation needs a managed firewall for outbound rules, which costs money.
  #checkov:skip=CKV_AZURE_236:Customer-managed keys not used (cost).
  #checkov:skip=CKV2_AZURE_49:Public workspace by design in Window 1 (ADR-004); Entra ID auth only, no app data.
  #checkov:skip=CKV2_AZURE_50:AML storage holds only synthetic training data and run artifacts (ADR-004).
  count                         = var.enable_aml ? 1 : 0
  name                          = "mlw-dr-${var.env}"
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  application_insights_id       = azurerm_application_insights.aml[0].id
  key_vault_id                  = azurerm_key_vault.aml[0].id
  storage_account_id            = azurerm_storage_account.aml[0].id
  public_network_access_enabled = true
  sku_name                      = "Basic"
  tags                          = local.tags

  identity {
    type = "SystemAssigned"
  }
}

# Min 0 nodes: costs nothing until a job runs. One 2-vCPU node fits the 4 vCPU quota.
resource "azurerm_machine_learning_compute_cluster" "cpu" {
  #checkov:skip=CKV_AZURE_150:Local auth is disabled at workspace level by AAD-only access; SSH is not enabled.
  count                         = var.enable_aml && var.enable_aml_compute ? 1 : 0
  name                          = "cpu-cluster"
  location                      = azurerm_resource_group.main.location
  machine_learning_workspace_id = azurerm_machine_learning_workspace.main[0].id
  vm_priority                   = "Dedicated"
  vm_size                       = var.aml_compute_vm_size
  local_auth_enabled            = false
  ssh_public_access_enabled     = false
  tags                          = local.tags

  scale_settings {
    min_node_count                       = 0
    max_node_count                       = 1
    scale_down_nodes_after_idle_duration = "PT5M"
  }

  identity {
    type = "SystemAssigned"
  }
}
