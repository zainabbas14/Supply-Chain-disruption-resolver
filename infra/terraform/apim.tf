# M5: API Management in front of the API (ADR-007).
#
# Consumption tier: billed per call with the first 1M calls/month free, so $0 for this project.
# It supports per-subscription rate-limit and quota, set-header and send-one-way-request - and NOT
# rate-limit-by-key, quota-by-key or llm-token-limit. So teams are products with one subscription
# each, and the LLM token budget is enforced by the API (the tokens are spent there anyway).
# The local gateway (resolver/gateway, infra/gateway/policy.toml) implements exactly this subset.

locals {
  # Same numbers as infra/gateway/policy.toml - tests/test_gateway.py fails if they drift apart.
  apim_teams = {
    "ops-emea"  = { rate_limit_calls = 60, rate_limit_period_s = 60, quota_calls = 20000, token_budget = 2000000 }
    "ops-apac"  = { rate_limit_calls = 20, rate_limit_period_s = 60, quota_calls = 5000, token_budget = 1000000 }
    "analytics" = { rate_limit_calls = 60, rate_limit_period_s = 60, quota_calls = 50000, token_budget = 30000 }
  }
  apim_operations = {
    health   = { method = "GET", url = "/health" }
    version  = { method = "GET", url = "/version" }
    extract  = { method = "POST", url = "/v1/extract" }
    score    = { method = "POST", url = "/v1/score" }
    triage   = { method = "POST", url = "/v1/triage" }
    feedback = { method = "POST", url = "/v1/feedback" }
  }
  shadow_url = var.enable_apim && var.enable_shadow ? "https://${azurerm_container_app.shadow[0].ingress[0].fqdn}" : ""
}

# Shared secret proving a request came through the gateway (the API stays public: Consumption has
# no VNet integration). Key Vault -> Container App secret on the API side; an encrypted named value
# on the APIM side (Key Vault-backed named values would need APIM to reach the private vault).
resource "random_password" "gateway_secret" {
  count   = var.enable_apim ? 1 : 0
  length  = 40
  special = false
}

resource "azurerm_key_vault_secret" "gateway_secret" {
  count           = var.enable_apim ? 1 : 0
  name            = "gateway-secret"
  value           = random_password.gateway_secret[0].result
  key_vault_id    = azurerm_key_vault.main.id
  content_type    = "text/plain"
  expiration_date = timeadd(timestamp(), "720h")
  tags            = local.tags
  depends_on      = [time_sleep.kv_rbac]

  lifecycle {
    ignore_changes = [expiration_date]
  }
}

resource "azurerm_api_management" "main" {
  #checkov:skip=CKV_AZURE_107:Consumption tier has no VNet integration (ADR-007); the API behind it requires the gateway secret instead.
  #checkov:skip=CKV_AZURE_174:Consumption tier cannot disable public network access - it is a public serverless gateway by design.
  count               = var.enable_apim ? 1 : 0
  name                = "apim-dr-${var.env}-${local.sfx}"
  location            = var.apim_location
  resource_group_name = azurerm_resource_group.main.name
  publisher_name      = "disruption-resolver"
  publisher_email     = var.alert_email != "" ? var.alert_email : "noreply@example.com"
  sku_name            = "Consumption_0"
  tags                = local.tags

  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_api_management_named_value" "gateway_secret" {
  count               = var.enable_apim ? 1 : 0
  name                = "gateway-secret"
  resource_group_name = azurerm_resource_group.main.name
  api_management_name = azurerm_api_management.main[0].name
  display_name        = "gateway-secret"
  secret              = true
  value               = random_password.gateway_secret[0].result
}

resource "azurerm_api_management_api" "resolver" {
  count                 = var.enable_apim ? 1 : 0
  name                  = "resolver"
  resource_group_name   = azurerm_resource_group.main.name
  api_management_name   = azurerm_api_management.main[0].name
  revision              = "1"
  display_name          = "Disruption Resolver"
  path                  = "resolver"
  protocols             = ["https"]
  service_url           = "https://${azurerm_container_app.api.ingress[0].fqdn}"
  subscription_required = true

  subscription_key_parameter_names {
    header = "Ocp-Apim-Subscription-Key"
    query  = "subscription-key"
  }
}

resource "azurerm_api_management_api_operation" "op" {
  for_each            = var.enable_apim ? local.apim_operations : {}
  operation_id        = each.key
  api_name            = azurerm_api_management_api.resolver[0].name
  api_management_name = azurerm_api_management.main[0].name
  resource_group_name = azurerm_resource_group.main.name
  display_name        = "${each.value.method} ${each.value.url}"
  method              = each.value.method
  url_template        = each.value.url
}

resource "azurerm_api_management_api_policy" "resolver" {
  count               = var.enable_apim ? 1 : 0
  api_name            = azurerm_api_management_api.resolver[0].name
  api_management_name = azurerm_api_management.main[0].name
  resource_group_name = azurerm_resource_group.main.name
  xml_content = templatefile("${path.module}/apim/api-policy.xml.tftpl", {
    shadow_url = local.shadow_url
    sample_pct = var.shadow_sample_pct
  })

  depends_on = [azurerm_api_management_named_value.gateway_secret]
}

resource "azurerm_api_management_product" "team" {
  for_each              = var.enable_apim ? local.apim_teams : {}
  product_id            = each.key
  api_management_name   = azurerm_api_management.main[0].name
  resource_group_name   = azurerm_resource_group.main.name
  display_name          = each.key
  subscription_required = true
  approval_required     = false
  published             = true
}

resource "azurerm_api_management_product_api" "team" {
  for_each            = var.enable_apim ? local.apim_teams : {}
  api_name            = azurerm_api_management_api.resolver[0].name
  product_id          = azurerm_api_management_product.team[each.key].product_id
  api_management_name = azurerm_api_management.main[0].name
  resource_group_name = azurerm_resource_group.main.name
}

resource "azurerm_api_management_product_policy" "team" {
  for_each            = var.enable_apim ? local.apim_teams : {}
  product_id          = azurerm_api_management_product.team[each.key].product_id
  api_management_name = azurerm_api_management.main[0].name
  resource_group_name = azurerm_resource_group.main.name
  xml_content         = templatefile("${path.module}/apim/product-policy.xml.tftpl", merge(each.value, { team = each.key }))
}

resource "azurerm_api_management_subscription" "team" {
  for_each            = var.enable_apim ? local.apim_teams : {}
  api_management_name = azurerm_api_management.main[0].name
  resource_group_name = azurerm_resource_group.main.name
  display_name        = "${each.key} key"
  product_id          = azurerm_api_management_product.team[each.key].id
  state               = "active"
  allow_tracing       = false
}
