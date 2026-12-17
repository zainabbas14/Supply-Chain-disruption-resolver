terraform {
  required_version = ">= 1.6"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    time = {
      source  = "hashicorp/time"
      version = "~> 0.12"
    }
  }

  # Window 1 uses local state on purpose: a remote backend needs a storage account that outlives
  # every `destroy`, i.e. something billing 24/7. State never leaves the laptop and is gitignored.
}

provider "azurerm" {
  subscription_id     = var.subscription_id
  storage_use_azuread = true # shared keys are disabled on the app storage account

  features {
    resource_group {
      # ACA creates a managed infra RG and AML adds resources; let destroy clean them up.
      prevent_deletion_if_contains_resources = false
    }
    key_vault {
      # Purge on destroy so the next session can reuse the same name without a 7-day wait.
      purge_soft_delete_on_destroy    = true
      recover_soft_deleted_key_vaults = true
    }
    machine_learning {
      purge_soft_deleted_workspace_on_destroy = true
    }
  }
}
