plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

plugin "azurerm" {
  enabled = true
  version = "0.33.0"
  source  = "github.com/terraform-linters/tflint-ruleset-azurerm"
}

# Environments are destroyed at the end of every session to stay at $0 (ADR-001, COSTS.md rule 4).
# prevent_destroy would block that. Re-enable for any long-lived environment.
rule "azurerm_resources_missing_prevent_destroy" {
  enabled = false
}
