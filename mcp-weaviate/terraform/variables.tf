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
# CONFIRMED against a real decoded token (2026-07-21, WORKOS-SETUP.md step 8): WorkOS
# does NOT emit a `groups` array. Directory Sync group membership only reaches the token
# via WorkOS Roles: a role mapped from the synced group produces a `role` (string, the
# role's auto-generated slug) and `roles` (array, same slugs — supports multiple roles).
# `roles` is the safer claim to check (works whether the user ends up with one role or
# several). APIM's Jwt.Claims collection returns string[] for both scalar and array
# claims, so the same Contains(...) check works for either name.
variable "oauth_groups_claim" {
  type    = string
  default = "roles"
}

# WorkOS auto-slugs a custom Role's display name (e.g. "UG1") to something like
# "org-ug1" — confirmed for UG1 in the POC. This is NOT guaranteed to be a fixed
# "org-<lowercase-name>" formula for every role; verify each of UG2/UG3/UG4's actual
# slug in the WorkOS Roles tab and override here if any differ from the computed guess.
variable "workos_role_slugs" {
  type    = map(string)
  default = {}
}

variable "budget_amount" { type = number }
variable "budget_start_date" { type = string }
variable "budget_contact_emails" { type = list(string) }

# --- MCP Authorization (self-hosted Entra DCR shim) — replaces WorkOS if enabled ---
# See DESIGN-oauth-entra-dcr-shim.md. Mutually exclusive with the WorkOS path
# (var.workos_issuer) — a precondition in entra_shim.tf enforces this. false (default) =
# byte-identical to today, nothing in entra_shim.tf deploys.
variable "entra_dcr_shim_enabled" {
  type    = bool
  default = false
}

variable "entra_shim_image_tag" {
  type    = string
  default = "v1"
}

variable "entra_shim_min_replicas" {
  type    = number
  default = 1
}

variable "entra_shim_max_replicas" {
  type    = number
  default = 5
}

# DESIGN-oauth-entra-dcr-shim.md §11 item 3: Postgres over Table Storage — the
# refresh-token reuse-detection compare-and-set (db.py: process_refresh_token) needs a
# real row lock (SELECT ... FOR UPDATE), which Table Storage doesn't offer.
variable "entra_shim_db_sku_name" {
  type    = string
  default = "B_Standard_B1ms" # cheapest burstable tier — dev/test posture, like apim_sku
}

variable "subnet_shim_db_cidr" {
  type    = string
  default = "10.40.6.0/24"
}

# DESIGN-oauth-entra-dcr-shim.md §6: bounded role-change propagation window. Shorter =
# faster revocation propagation, more frequent refresh round trips.
variable "opaque_access_token_ttl_seconds" {
  type    = number
  default = 900
}

# §8: unconditional expiry for abandoned/never-completed registrations.
variable "entra_shim_registration_expiry_days" {
  type    = number
  default = 90
}
