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

# --- M5 -------------------------------------------------------------------------------------------
output "apim_gateway_url" {
  value = var.enable_apim ? "${azurerm_api_management.main[0].gateway_url}/resolver" : null
}

output "shadow_url" {
  value = local.shadow_url != "" ? local.shadow_url : null
}

# terraform output -json apim_subscription_keys | jq   (sensitive: never printed by plan/apply)
output "apim_subscription_keys" {
  value     = var.enable_apim ? { for k, s in azurerm_api_management_subscription.team : k => s.primary_key } : null
  sensitive = true
}

# --- M8 -------------------------------------------------------------------------------------------
output "llama_apps" {
  value = { for k, a in azurerm_container_app.llama : k => a.name }
}
