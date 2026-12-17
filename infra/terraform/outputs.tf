output "resource_group" {
  value = azurerm_resource_group.main.name
}

output "api_url" {
  value = "https://${azurerm_container_app.api.ingress[0].fqdn}"
}

output "storage_account" {
  value = azurerm_storage_account.app.name
}

output "key_vault" {
  value = azurerm_key_vault.main.name
}

output "aml_workspace" {
  value = var.enable_aml ? azurerm_machine_learning_workspace.main[0].name : null
}

# Values to put in GitHub repo secrets/variables for OIDC login (none of them are secrets).
output "github_oidc" {
  value = {
    AZURE_CLIENT_ID       = azurerm_user_assigned_identity.github.client_id
    AZURE_TENANT_ID       = data.azurerm_client_config.current.tenant_id
    AZURE_SUBSCRIPTION_ID = var.subscription_id
  }
}
