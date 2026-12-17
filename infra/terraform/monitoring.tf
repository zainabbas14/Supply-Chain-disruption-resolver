resource "azurerm_log_analytics_workspace" "main" {
  name                = "log-dr-${var.env}"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = "PerGB2018"
  retention_in_days   = 30
  daily_quota_gb      = 0.5 # hard ingestion cap: a log storm can't eat the credit
  tags                = local.tags
}
