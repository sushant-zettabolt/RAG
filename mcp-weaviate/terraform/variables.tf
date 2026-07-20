variable "prefix" { type = string }
variable "location" { type = string }
variable "tags" {
  type    = map(string)
  default = {}
}

variable "vnet_cidr" { type = string }
variable "subnet_aca_cidr" { type = string }
variable "subnet_weaviate_cidr" { type = string }
variable "subnet_pep_cidr" { type = string }
variable "weaviate_private_ip" { type = string }

variable "weaviate_vm_size" { type = string }
variable "weaviate_disk_gb" { type = number }
variable "weaviate_image" { type = string }

variable "mcp_min_replicas" { type = number }
variable "mcp_max_replicas" { type = number }
variable "mcp_image_tag" { type = string }

# --- Embeddings ---
# The MCP tools embed the caller's query, so the service needs a provider in Azure
# too. Ingested vectors must come from the same model and width or retrieval is noise.
variable "embedding_provider" {
  type    = string
  default = "jina"
  validation {
    condition     = contains(["jina", "fake"], var.embedding_provider)
    error_message = "embedding_provider must be \"jina\" or \"fake\"."
  }
}
variable "embedding_model" {
  type    = string
  default = "jina-embeddings-v3"
}
variable "embedding_dim" {
  type    = number
  default = 1024
}
# Never put this in terraform.tfvars — that file is committed. Pass it as
# TF_VAR_jina_api_key, or leave empty when embedding_provider = "fake".
variable "jina_api_key" {
  type      = string
  default   = ""
  sensitive = true
}

variable "apim_sku" { type = string }
variable "apim_publisher_name" { type = string }
variable "apim_publisher_email" { type = string }

variable "rate_limit_retrieve" { type = number }
variable "rate_limit_ingest" { type = number }
variable "rate_limit_public" { type = number }

variable "private_networking" {
  type    = bool
  default = false
}
# Logical group names that documents carry in securityGroups. One Entra security group,
# one /mcp/<name>/ mount, one APIM operation set + 401/403 policy, and one GROUP_MAP
# entry are generated per name. terraform.tfvars sets the deployed value.
variable "security_groups" {
  type    = list(string)
  default = ["UG1", "UG2", "UG3", "UG4"]
}
variable "enable_front_door" {
  type    = bool
  default = false
}
variable "enable_kv_private_endpoint" {
  type    = bool
  default = false
}
variable "log_retention_days" {
  type    = number
  default = 30
}

# --- MCP Authorization (OAuth via WorkOS AuthKit) ---
# WorkOS is the OAuth authorization server the MCP client (Claude) logs in through; it
# federates SSO + SCIM to Entra ID, so the user signs in with their corporate account
# once and Claude refreshes silently. APIM validates the WorkOS-issued JWT. Fill these
# from the WorkOS dashboard after the POC (WORKOS-SETUP.md). Empty issuer = OAuth off,
# nothing OAuth-related deploys, and the existing endpoints are unchanged.
variable "workos_issuer" {
  type    = string
  default = "" # e.g. https://<tenant>.authkit.app  (WorkOS token `iss`)
}
variable "workos_audience" {
  type    = string
  default = "" # the MCP resource identifier WorkOS mints tokens for (token `aud`)
}
# The claim WorkOS maps Entra group membership into. VERIFY against a decoded token in
# the POC before wiring the per-group check — WorkOS may surface groups as `groups`,
# a roles array, or org membership depending on how the connection is mapped.
variable "oauth_groups_claim" {
  type    = string
  default = "groups"
}

variable "budget_amount" { type = number }
variable "budget_start_date" { type = string }
variable "budget_contact_emails" { type = list(string) }
