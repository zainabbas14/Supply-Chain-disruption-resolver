# M8: the fine-tuned extractor (llama.cpp, CPU) as Container Apps - the compose `llama` and
# `llama-shadow` services, in Azure.
#
# The GGUF never leaves private storage: an init container (the API image, same managed identity)
# streams it from the `models` container over the private endpoint into an EmptyDir volume, and
# logs its md5; llama.cpp then serves it. Ingress is internal: only apps in the environment (the
# API and its shadow) can call http://<app-name>/v1. Sizing as run in Window 2: primary llama
# 1.75 vCPU / 3.5 GiB + init 0.5 / 1 GiB = 2.25 / 4.5 GiB; shadow 1.0 / 2 GiB + init = 1.5 / 3 GiB.
# The init container needs >= 0.5 vCPU: a container's ephemeral storage is set by its CPU (1 GiB at
# 0.25), and the GGUF is ~1 GB. min_replicas = 1 while the demo runs - a cold start re-fetches
# 1 GB (measured: ~9.5 s over the private endpoint). Consumption billing (ADR-008).

locals {
  llama_all = {
    primary = {
      name = "ca-dr-llama-${var.env}", blob = var.slm_model_blob, alias = "extractor",
      cpu  = 1.75, memory = "3.5Gi", threads = 2, on = var.enable_slm
    }
    shadow = {
      name  = "ca-dr-llama-shadow-${var.env}", blob = var.shadow_slm_model_blob,
      alias = "extractor-shadow", cpu = 1.0, memory = "2Gi", threads = 1,
      on    = var.enable_slm && var.enable_apim && var.enable_shadow
    }
  }
  llama_apps = { for k, v in local.llama_all : k => v if v.on }
}

resource "azurerm_container_app" "llama" {
  for_each                     = local.llama_apps
  name                         = each.value.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  ingress {
    external_enabled = false # environment-internal: the API calls http://<name>/v1
    target_port      = 8080
    transport        = "http"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 1
    max_replicas = 1

    volume {
      name         = "models"
      storage_type = "EmptyDir"
    }

    init_container {
      name    = "fetch-model"
      image   = var.api_image
      cpu     = 0.5 # NOT 0.25: ephemeral storage follows CPU (0.25 -> 1 GiB) and a ~1 GB GGUF
      memory  = "1Gi" # plus the image's own files does not fit: exit 137 in Window 2. 0.5 -> 2 GiB
      command = ["python", "-m", "resolver.serving.fetch_model"]
      args    = ["blob://${azurerm_storage_container.models.name}/${each.value.blob}", "/models/extractor.gguf"]

      env {
        name  = "RESOLVER_BLOB_BACKEND"
        value = "azure"
      }
      env {
        name  = "RESOLVER_BLOB_ACCOUNT_URL"
        value = azurerm_storage_account.app.primary_blob_endpoint
      }
      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.app.client_id
      }

      volume_mounts {
        name = "models"
        path = "/models"
      }
    }

    container {
      name   = "llama"
      image  = var.llama_image
      cpu    = each.value.cpu
      memory = each.value.memory
      args = ["-m", "/models/extractor.gguf", "--host", "0.0.0.0", "--port", "8080", "-c", "2048",
      "--alias", each.value.alias, "-t", tostring(each.value.threads)]

      volume_mounts {
        name = "models"
        path = "/models"
      }

      readiness_probe {
        transport = "HTTP"
        path      = "/health" # llama.cpp answers 503 while the model is loading
        port      = 8080
      }
    }
  }

  depends_on = [
    azurerm_role_assignment.app_blob,
    azurerm_private_endpoint.blob,
  ]
}
