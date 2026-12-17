variable "subscription_id" {
  description = "Azure subscription (free trial). Required by azurerm 4.x."
  type        = string
}

variable "location" {
  description = "Region. Central India: all services available, 4 vCPU free-trial quota verified."
  type        = string
  default     = "centralindia"
}

variable "env" {
  description = "Short environment name used in resource names."
  type        = string
  default     = "w1"
  validation {
    condition     = can(regex("^[a-z0-9]{2,6}$", var.env))
    error_message = "env must be 2-6 lowercase letters/digits (it goes into storage account names)."
  }
}

variable "session" {
  description = "Session tag (e.g. 2026-12-27) so Cost Management can attribute spend per session."
  type        = string
}

variable "admin_ips" {
  description = "Your public IPv4 address(es), plain IPs (no /32). Only these can reach storage and Key Vault data planes from outside the VNet."
  type        = list(string)
  validation {
    condition     = alltrue([for ip in var.admin_ips : can(regex("^\\d{1,3}(\\.\\d{1,3}){3}$", ip))])
    error_message = "admin_ips must be plain IPv4 addresses like 203.0.113.7."
  }
}

variable "alert_email" {
  description = "Email for budget alerts. Empty string disables the resource-group budget."
  type        = string
  default     = ""
}

variable "budget_usd" {
  description = "Monthly budget for the resource group (alerts only; the free trial spending limit is the hard stop)."
  type        = number
  default     = 30
}

variable "api_image" {
  description = "API container image. Public GHCR image pushed by CI (no paid registry)."
  type        = string
  default     = "ghcr.io/zainabbas14/supply-chain-disruption-resolver:main"
}

variable "aca_internal" {
  description = "Internal-only Container Apps environment. false in Window 1 (public demo URL, private backends); true in Window 2 behind APIM."
  type        = bool
  default     = false
}

variable "github_repo" {
  description = "owner/repo trusted for OIDC. Case must match GitHub's token subject exactly."
  type        = string
  default     = "zainabbas14/Supply-Chain-disruption-resolver"
}

variable "enable_aml" {
  description = "Create the AML workspace (control plane is free; pays only for its storage/KV/App Insights)."
  type        = bool
  default     = true
}

variable "enable_aml_compute" {
  description = "Create a CPU compute cluster (min 0 nodes, so $0 when idle). Fits the 4 vCPU free-trial quota."
  type        = bool
  default     = false
}

variable "aml_compute_vm_size" {
  description = "2 vCPU so a single node stays inside the 4 vCPU regional quota."
  type        = string
  default     = "Standard_DS2_v2"
}
