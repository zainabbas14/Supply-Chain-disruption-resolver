data "azurerm_client_config" "current" {}

resource "random_string" "suffix" {
  length  = 5
  upper   = false
  special = false
}

locals {
  sfx = random_string.suffix.result
  tags = {
    project    = "disruption-resolver"
    env        = var.env
    session    = var.session
    managed_by = "terraform"
    teardown   = "same-day" # COSTS.md rule 4
  }
}

resource "azurerm_resource_group" "main" {
  name     = "rg-dr-${var.env}"
  location = var.location
  tags     = local.tags
}

# Alerts only. The hard stop is the free trial's spending limit (quotaId FreeTrial, spendingLimit On).
resource "azurerm_consumption_budget_resource_group" "main" {
  count             = var.alert_email == "" ? 0 : 1
  name              = "budget-dr-${var.env}"
  resource_group_id = azurerm_resource_group.main.id
  amount            = var.budget_usd
  time_grain        = "Monthly"

  time_period {
    start_date = formatdate("YYYY-MM-01'T'00:00:00Z", timestamp())
  }

  notification {
    enabled        = true
    threshold      = 25
    operator       = "GreaterThan"
    contact_emails = [var.alert_email]
  }

  notification {
    enabled        = true
    threshold      = 75
    operator       = "GreaterThan"
    contact_emails = [var.alert_email]
  }

  lifecycle {
    ignore_changes = [time_period]
  }
}
