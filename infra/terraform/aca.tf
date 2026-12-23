# Workload-profiles environment with only the Consumption profile: serverless billing, scale to
# zero, no dedicated nodes -> no VM quota consumed (the free trial has 4 vCPUs per region).
resource "azurerm_container_app_environment" "main" {
  name                               = "cae-dr-${var.env}"
  location                           = azurerm_resource_group.main.location
  resource_group_name                = azurerm_resource_group.main.name
  log_analytics_workspace_id         = azurerm_log_analytics_workspace.main.id
  infrastructure_subnet_id           = azurerm_subnet.aca.id
  infrastructure_resource_group_name = "rg-dr-${var.env}-aca-infra"
  internal_load_balancer_enabled     = var.aca_internal
  tags                               = local.tags

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

resource "azurerm_container_app" "api" {
  name                         = "ca-dr-api-${var.env}"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Multiple" # M5: shadow/canary revisions with traffic weights
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  # Key Vault reference resolved by ACA with the app's managed identity, over the private endpoint.
  secret {
    name                = "carrier-api-token"
    key_vault_secret_id = azurerm_key_vault_secret.carrier_api_token.versionless_id
    identity            = azurerm_user_assigned_identity.app.id
  }

  # M5: with APIM, the API only answers requests carrying the gateway secret (ADR-007).
  dynamic "secret" {
    for_each = var.enable_apim ? [1] : []
    content {
      name                = "gateway-secret"
      key_vault_secret_id = azurerm_key_vault_secret.gateway_secret[0].versionless_id
      identity            = azurerm_user_assigned_identity.app.id
    }
  }

  ingress {
    external_enabled = true # public: APIM Consumption has no VNet path; guarded by the gateway secret
    target_port      = 8000
    transport        = "auto"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 0 # scale to zero: $0 while idle
    max_replicas = 1

    container {
      name   = "api"
      image  = var.api_image
      cpu    = 0.5
      memory = "1Gi"

      env {
        name  = "RESOLVER_BLOB_BACKEND"
        value = "azure"
      }
      env {
        name  = "RESOLVER_BLOB_ACCOUNT_URL"
        value = azurerm_storage_account.app.primary_blob_endpoint
      }
      env {
        name  = "RESOLVER_BLOB_CONTAINER"
        value = azurerm_storage_container.resolver.name
      }
      env {
        name  = "RESOLVER_BREACH_MODEL_URI"
        value = "blob://models/breach_model/bundle.joblib"
      }
      env {
        name  = "RESOLVER_EXTRACTOR_BACKEND"
        value = var.enable_slm ? "llm" : "rules" # M8: llama.cpp app in the same environment
      }
      dynamic "env" {
        for_each = { for k, v in {
          RESOLVER_LLM_BASE_URL  = "http://ca-dr-llama-${var.env}/v1" # = llama.tf primary
          RESOLVER_LLM_MODEL     = "extractor"
          RESOLVER_LLM_TIMEOUT_S = "60"
        } : k => v if var.enable_slm }
        content {
          name  = env.key
          value = env.value
        }
      }
      env {
        # DefaultAzureCredential picks the user-assigned identity with this client id.
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.app.client_id
      }
      env {
        name        = "CARRIER_API_TOKEN"
        secret_name = "carrier-api-token"
      }
      dynamic "env" {
        for_each = var.enable_apim ? [1] : []
        content {
          name        = "RESOLVER_GATEWAY_SECRET"
          secret_name = "gateway-secret"
        }
      }

      liveness_probe {
        transport        = "HTTP"
        path             = "/health"
        port             = 8000
        initial_delay    = 10
        interval_seconds = 30
      }
    }

    http_scale_rule {
      name                = "http"
      concurrent_requests = "20"
    }
  }

  depends_on = [
    azurerm_role_assignment.app_blob,
    azurerm_role_assignment.app_kv_secrets,
    azurerm_private_endpoint.vault,
    azurerm_private_endpoint.blob,
    azurerm_container_app.llama, # M8: SLM up before the API switches to it (empty when off)
  ]
}
