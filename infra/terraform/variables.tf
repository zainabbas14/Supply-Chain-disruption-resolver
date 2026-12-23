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
  description = "Internal-only Container Apps environment. Keep false with APIM Consumption: it has no VNet integration, so the API stays public and instead rejects calls without the gateway secret (ADR-007)."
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

# --- M5: API Management (Consumption) in front of the API, plus a shadow revision -----------------
variable "enable_apim" {
  description = "Create API Management (Consumption: first 1M calls/month free) with one product + subscription per team, and require the gateway secret at the API."
  type        = bool
  default     = false
}

variable "apim_location" {
  description = "APIM Consumption is not offered in every region; South India has had it since 2019. Cross-region hop to the Central India API is ~10 ms."
  type        = string
  default     = "southindia"
}

variable "enable_shadow" {
  description = "Second Container App (scale to zero) that receives a sampled copy of served traffic from APIM and logs to shadow/. Needs enable_apim."
  type        = bool
  default     = false
}

variable "shadow_image" {
  description = "Image for the shadow revision. Empty = same as api_image."
  type        = string
  default     = ""
}

variable "shadow_extractor_backend" {
  description = "Extractor backend for the shadow revision (rules | llm)."
  type        = string
  default     = "rules"
  validation {
    condition     = contains(["rules", "llm"], var.shadow_extractor_backend)
    error_message = "shadow_extractor_backend must be rules or llm."
  }
}

variable "shadow_sample_pct" {
  description = "Percent of served POST /v1/triage and /v1/extract calls mirrored to the shadow (local gateway: shadow.sample)."
  type        = number
  default     = 25
  validation {
    condition     = var.shadow_sample_pct >= 0 && var.shadow_sample_pct <= 100
    error_message = "shadow_sample_pct must be between 0 and 100."
  }
}

# --- M8: the fine-tuned SLM on Container Apps (Window 2) ------------------------------------------
variable "enable_slm" {
  description = "Run llama.cpp Container Apps serving the extractor GGUF from private blob storage, and switch the API (and shadow) to the SLM."
  type        = bool
  default     = false
}

variable "llama_image" {
  description = "Public llama.cpp server image (same as compose)."
  type        = string
  default     = "ghcr.io/ggml-org/llama.cpp:server"
}

variable "slm_model_blob" {
  description = "GGUF served in production, in the 'models' container (make upload-slm)."
  type        = string
  default     = "extractor/extractor-v3.gguf"
}

variable "shadow_slm_model_blob" {
  description = "GGUF for the shadow (challenger) llama app."
  type        = string
  default     = "extractor/extractor-v2.gguf"
}
