# M5: shadow revision. APIM mirrors a sample of the traffic production served to this app
# (<send-one-way-request>); clients never see its answers. It logs to shadow/ in the same storage
# account, so `resolver-gateway report` pairs its decisions with production's per notice.
# Scale to zero like the API: $0 while idle. A separate app rather than an ACA revision label,
# because a challenger needs different config (extractor) as well as a different image.
resource "azurerm_container_app" "shadow" {
  count                        = var.enable_apim && var.enable_shadow ? 1 : 0
  name                         = "ca-dr-shadow-${var.env}"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  secret {
    name                = "gateway-secret"
    key_vault_secret_id = azurerm_key_vault_secret.gateway_secret[0].versionless_id
    identity            = azurerm_user_assigned_identity.app.id
  }

  ingress {
    external_enabled = true # APIM Consumption calls it over the internet; gateway secret required
    target_port      = 8000
    transport        = "auto"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 0
    max_replicas = 1

    container {
      name   = "api"
      image  = var.shadow_image != "" ? var.shadow_image : var.api_image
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
        value = var.enable_slm ? "llm" : var.shadow_extractor_backend
      }
      dynamic "env" {
        for_each = { for k, v in {
          RESOLVER_LLM_BASE_URL  = "http://ca-dr-llama-shadow-${var.env}/v1" # = llama.tf shadow
          RESOLVER_LLM_MODEL     = "extractor-shadow"
          RESOLVER_LLM_TIMEOUT_S = "120" # nobody waits on the shadow
        } : k => v if var.enable_slm }
        content {
          name  = env.key
          value = env.value
        }
      }
      env {
        name  = "RESOLVER_INFERENCE_LOG_PREFIX"
        value = "shadow" # never pollutes the production inference log M6 monitors
      }
      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.app.client_id
      }
      env {
        name        = "RESOLVER_GATEWAY_SECRET"
        secret_name = "gateway-secret"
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
    azurerm_container_app.llama,
  ]
}
