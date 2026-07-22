# ---------------------------------------------------------------------------
# Self-hosted Entra DCR shim (DESIGN-oauth-entra-dcr-shim.md). Replaces WorkOS as the
# MCP authorization server, federating directly to Entra ID. Everything here is gated
# on var.entra_dcr_shim_enabled — false (default) means none of this deploys and the
# existing WorkOS/Entra-direct paths are unaffected.
# ---------------------------------------------------------------------------
locals {
  shim_enabled = var.entra_dcr_shim_enabled
  shim_issuer  = local.shim_enabled ? "${azurerm_api_management.apim.gateway_url}/shim-oauth" : ""
}

resource "terraform_data" "shim_mutually_exclusive_with_workos" {
  lifecycle {
    precondition {
      condition     = !(var.entra_dcr_shim_enabled && var.workos_issuer != "")
      error_message = "entra_dcr_shim_enabled and workos_issuer are mutually exclusive authorization servers — enable only one."
    }
  }
}

# --- Entra: the ONE static upstream client app (§3) --------------------------------
resource "azuread_application" "shim_upstream" {
  count            = local.shim_enabled ? 1 : 0
  display_name     = "${var.prefix}-entra-shim-upstream"
  sign_in_audience = "AzureADMyOrg"

  web {
    # MUST go through APIM (local.shim_issuer), not the container's own raw FQDN.
    # Entra redirects the USER'S BROWSER here after login — a direct browser
    # navigation, not something APIM forwards on the container's behalf — and the
    # container's ingress only allow-lists APIM's own IPs (see ip_security_restriction
    # below). Pointing this at the container's FQDN directly caused a real, live
    # "RBAC: access denied" failure (2026-07-22): the browser's request came from the
    # user's own IP, not APIM's, and got rejected at the ingress layer before it ever
    # reached the app. /callback is already a routed APIM operation (shim_oauth_ops
    # below) — this just needed to actually use that path as the redirect target.
    redirect_uris = ["${local.shim_issuer}/callback"]
  }

  required_resource_access {
    resource_app_id = azuread_application.api.client_id
    resource_access {
      id   = random_uuid.shim_access_scope[0].result
      type = "Scope"
    }
  }
}

resource "azuread_application_password" "shim_upstream" {
  count          = local.shim_enabled ? 1 : 0
  application_id = azuread_application.shim_upstream[0].id
  display_name   = "shim-secret"
}

resource "azuread_service_principal" "shim_upstream" {
  count     = local.shim_enabled ? 1 : 0
  client_id = azuread_application.shim_upstream[0].client_id
}

# --- Key Vault: everything secret the shim needs at runtime -------------------------
resource "azurerm_key_vault_secret" "shim_upstream_secret" {
  count        = local.shim_enabled ? 1 : 0
  name         = "entra-shim-upstream-client-secret"
  value        = azuread_application_password.shim_upstream[0].value
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [time_sleep.kv_rbac]
}

resource "random_password" "shim_introspect_secret" {
  count   = local.shim_enabled ? 1 : 0
  length  = 48
  special = false
}

resource "azurerm_key_vault_secret" "shim_introspect_secret" {
  count        = local.shim_enabled ? 1 : 0
  name         = "entra-shim-introspect-secret"
  value        = random_password.shim_introspect_secret[0].result
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [time_sleep.kv_rbac]
}

resource "random_password" "shim_admin_secret" {
  count   = local.shim_enabled ? 1 : 0
  length  = 48
  special = false
}

resource "azurerm_key_vault_secret" "shim_admin_secret" {
  count        = local.shim_enabled ? 1 : 0
  name         = "entra-shim-admin-secret"
  value        = random_password.shim_admin_secret[0].result
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [time_sleep.kv_rbac]
}

# Envelope-encryption KEK (DESIGN-oauth-entra-dcr-shim.md §6/§8 amendment) — wraps the
# per-record DEK that encrypts each device's real Entra tokens. Lives ONLY in Key Vault,
# never alongside the data it protects (the Postgres device registry, below).
resource "random_id" "shim_kek" {
  count       = local.shim_enabled ? 1 : 0
  byte_length = 32
}

resource "azurerm_key_vault_secret" "shim_kek" {
  count        = local.shim_enabled ? 1 : 0
  name         = "entra-shim-kek"
  value        = random_id.shim_kek[0].b64_std
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [time_sleep.kv_rbac]
}

resource "random_password" "shim_db_admin" {
  count   = local.shim_enabled ? 1 : 0
  length  = 32
  special = false
}

resource "azurerm_key_vault_secret" "shim_db_url" {
  count        = local.shim_enabled ? 1 : 0
  name         = "entra-shim-database-url"
  value        = "postgresql://${azurerm_postgresql_flexible_server.shim[0].administrator_login}:${random_password.shim_db_admin[0].result}@${azurerm_postgresql_flexible_server.shim[0].fqdn}:5432/shimdb?sslmode=require"
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [time_sleep.kv_rbac]
}

# --- Postgres Flexible Server: the device registry (§6, §11 item 3) -----------------
# VNet-integrated (not public) — this DB holds envelope-encrypted refresh tokens for
# every device of every employee in the org, the single highest-value target in the
# whole system (2026-07-22 security review). Burstable/cheapest SKU: same dev/test cost
# posture as apim_sku's Developer_1.
resource "azurerm_private_dns_zone" "shim_db" {
  count               = local.shim_enabled ? 1 : 0
  name                = "${var.prefix}.postgres.database.azure.com"
  resource_group_name = azurerm_resource_group.rg.name
}

resource "azurerm_private_dns_zone_virtual_network_link" "shim_db" {
  count                 = local.shim_enabled ? 1 : 0
  name                  = "${var.prefix}-shim-db-dns-link"
  private_dns_zone_name = azurerm_private_dns_zone.shim_db[0].name
  resource_group_name   = azurerm_resource_group.rg.name
  virtual_network_id    = azurerm_virtual_network.vnet.id
}

resource "azurerm_postgresql_flexible_server" "shim" {
  count                         = local.shim_enabled ? 1 : 0
  name                          = "${var.prefix}-shim-pg-${local.suffix}"
  resource_group_name           = azurerm_resource_group.rg.name
  location                      = azurerm_resource_group.rg.location
  version                       = "16"
  administrator_login           = "shimadmin"
  administrator_password        = random_password.shim_db_admin[0].result
  storage_mb                    = 32768
  sku_name                      = var.entra_shim_db_sku_name
  delegated_subnet_id           = azurerm_subnet.shim_db[0].id
  private_dns_zone_id           = azurerm_private_dns_zone.shim_db[0].id
  public_network_access_enabled = false

  depends_on = [azurerm_private_dns_zone_virtual_network_link.shim_db]

  lifecycle {
    # `zone` isn't set here — Azure auto-assigns one at creation. The provider then
    # tries to reconcile it back to null (nothing declared) on every plan, but errors
    # on apply: zone can only change via a high_availability standby-zone exchange, not
    # a plain update. Hit live 2026-07-22 mid-apply; same category of issue as
    # identity.tf's identifier_uris fix — an Azure-assigned value this config never set
    # intentionally, so stop trying to manage it.
    ignore_changes = [zone]
  }
}

resource "azurerm_postgresql_flexible_server_database" "shim" {
  count     = local.shim_enabled ? 1 : 0
  name      = "shimdb"
  server_id = azurerm_postgresql_flexible_server.shim[0].id
}

# --- Identity + KV/ACR access for the shim container --------------------------------
resource "azurerm_user_assigned_identity" "entra_shim" {
  count               = local.shim_enabled ? 1 : 0
  name                = "${var.prefix}-entra-shim-mi"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
}

resource "azurerm_role_assignment" "entra_shim_acrpull" {
  count                = local.shim_enabled ? 1 : 0
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.entra_shim[0].principal_id
}

resource "azurerm_role_assignment" "entra_shim_kv" {
  count                = local.shim_enabled ? 1 : 0
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.entra_shim[0].principal_id
}

# --- Build & push the shim image (mirrors acr.tf's build_push for the MCP image) ----
resource "terraform_data" "shim_build_push" {
  count            = local.shim_enabled ? 1 : 0
  triggers_replace = [var.entra_shim_image_tag, filemd5("${path.module}/../entra-shim/Dockerfile")]
  provisioner "local-exec" {
    command = <<-EOT
      set -e
      az acr login --name ${azurerm_container_registry.acr.name}
      docker build -t ${azurerm_container_registry.acr.login_server}/entra-shim:${var.entra_shim_image_tag} ${path.module}/../entra-shim
      docker push ${azurerm_container_registry.acr.login_server}/entra-shim:${var.entra_shim_image_tag}
    EOT
  }
  depends_on = [azurerm_container_registry.acr]
}

# --- The shim container app ----------------------------------------------------------
resource "azurerm_container_app" "entra_shim" {
  count                        = local.shim_enabled ? 1 : 0
  name                         = "${var.prefix}-entra-shim"
  container_app_environment_id = azurerm_container_app_environment.cae.id
  resource_group_name          = azurerm_resource_group.rg.name
  revision_mode                = "Single"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.entra_shim[0].id]
  }

  registry {
    server   = azurerm_container_registry.acr.login_server
    identity = azurerm_user_assigned_identity.entra_shim[0].id
  }

  secret {
    name                = "upstream-client-secret"
    identity            = azurerm_user_assigned_identity.entra_shim[0].id
    key_vault_secret_id = azurerm_key_vault_secret.shim_upstream_secret[0].versionless_id
  }
  secret {
    name                = "introspect-secret"
    identity            = azurerm_user_assigned_identity.entra_shim[0].id
    key_vault_secret_id = azurerm_key_vault_secret.shim_introspect_secret[0].versionless_id
  }
  secret {
    name                = "admin-secret"
    identity            = azurerm_user_assigned_identity.entra_shim[0].id
    key_vault_secret_id = azurerm_key_vault_secret.shim_admin_secret[0].versionless_id
  }
  secret {
    name                = "kek"
    identity            = azurerm_user_assigned_identity.entra_shim[0].id
    key_vault_secret_id = azurerm_key_vault_secret.shim_kek[0].versionless_id
  }
  secret {
    name                = "database-url"
    identity            = azurerm_user_assigned_identity.entra_shim[0].id
    key_vault_secret_id = azurerm_key_vault_secret.shim_db_url[0].versionless_id
  }

  ingress {
    external_enabled = !var.private_networking
    target_port      = 8091
    transport        = "http"

    # Same defense-in-depth as mcp.tf: only APIM's own IPs may reach this container
    # directly. The public-facing endpoints (/register, /authorize, /callback,
    # /consent, /token) are reached VIA APIM's gateway, which then forwards from its
    # own IP; /introspect and /admin/* are reached the same way (APIM's send-request /
    # forward-request), never registered as public-facing routes anywhere else.
    dynamic "ip_security_restriction" {
      for_each = var.private_networking ? [] : azurerm_api_management.apim.public_ip_addresses
      content {
        name             = "allow-apim-${ip_security_restriction.key}"
        action           = "Allow"
        ip_address_range = "${ip_security_restriction.value}/32"
        description      = "APIM gateway is the only permitted caller"
      }
    }

    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    min_replicas = var.entra_shim_min_replicas
    max_replicas = var.entra_shim_max_replicas
    container {
      name   = "entra-shim"
      image  = "${azurerm_container_registry.acr.login_server}/entra-shim:${var.entra_shim_image_tag}"
      cpu    = 0.5
      memory = "1Gi"

      env {
        name  = "ENTRA_TENANT_ID"
        value = data.azurerm_client_config.current.tenant_id
      }
      env {
        name  = "ENTRA_UPSTREAM_CLIENT_ID"
        value = azuread_application.shim_upstream[0].client_id
      }
      env {
        name        = "ENTRA_UPSTREAM_CLIENT_SECRET"
        secret_name = "upstream-client-secret"
      }
      env {
        name  = "ENTRA_RESOURCE_APP_ID"
        value = azuread_application.api.client_id
      }
      env {
        # Must match azuread_application.shim_upstream's redirect_uris exactly (both
        # derive from local.shim_issuer) — this is what the shim uses to build its own
        # redirect_uri when talking to Entra (config.py's shim_callback_url property).
        name  = "SHIM_PUBLIC_BASE_URL"
        value = local.shim_issuer
      }
      env {
        name        = "SHIM_DATABASE_URL"
        secret_name = "database-url"
      }
      env {
        name        = "SHIM_INTROSPECT_SHARED_SECRET"
        secret_name = "introspect-secret"
      }
      env {
        name        = "SHIM_ADMIN_SHARED_SECRET"
        secret_name = "admin-secret"
      }
      env {
        name        = "SHIM_KEK_B64"
        secret_name = "kek"
      }
      env {
        name  = "OPAQUE_ACCESS_TOKEN_TTL_SECONDS"
        value = tostring(var.opaque_access_token_ttl_seconds)
      }
      env {
        name  = "REGISTRATION_EXPIRY_DAYS"
        value = tostring(var.entra_shim_registration_expiry_days)
      }
      env {
        name  = "APPLICATIONINSIGHTS_CONNECTION_STRING"
        value = azurerm_application_insights.appi.connection_string
      }
    }
  }

  depends_on = [
    terraform_data.shim_build_push,
    azurerm_role_assignment.entra_shim_acrpull,
    azurerm_role_assignment.entra_shim_kv,
    azurerm_postgresql_flexible_server_database.shim,
  ]
}

# --- APIM: Key-Vault-backed named values for the two shared secrets ------------------
# Neither secret's plaintext ever lands in the rendered policy XML (only `{{name}}`
# references do) or needs to be passed through as a Terraform template var.
resource "azurerm_api_management_named_value" "shim_introspect_secret" {
  count               = local.shim_enabled ? 1 : 0
  name                = "entra-shim-introspect-secret"
  resource_group_name = azurerm_resource_group.rg.name
  api_management_name = azurerm_api_management.apim.name
  display_name        = "entra-shim-introspect-secret"
  secret              = true
  value_from_key_vault {
    secret_id = azurerm_key_vault_secret.shim_introspect_secret[0].id
  }
  depends_on = [azurerm_role_assignment.apim_kv]
}

resource "azurerm_api_management_named_value" "shim_admin_secret" {
  count               = local.shim_enabled ? 1 : 0
  name                = "entra-shim-admin-secret"
  resource_group_name = azurerm_resource_group.rg.name
  api_management_name = azurerm_api_management.apim.name
  display_name        = "entra-shim-admin-secret"
  secret              = true
  value_from_key_vault {
    secret_id = azurerm_key_vault_secret.shim_admin_secret[0].id
  }
  depends_on = [azurerm_role_assignment.apim_kv]
}

resource "azurerm_role_assignment" "apim_kv" {
  count                = local.shim_enabled ? 1 : 0
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_api_management.apim.identity[0].principal_id
}

# --- APIM: public OAuth endpoints (register/authorize/callback/consent/token) -------
resource "azurerm_api_management_api" "shim_oauth" {
  count                 = local.shim_enabled ? 1 : 0
  name                  = "shim-oauth-api"
  resource_group_name   = azurerm_resource_group.rg.name
  api_management_name   = azurerm_api_management.apim.name
  revision              = "1"
  display_name          = "Entra DCR Shim OAuth"
  path                  = "shim-oauth"
  protocols             = ["https"]
  subscription_required = false
  service_url           = "https://${azurerm_container_app.entra_shim[0].ingress[0].fqdn}"
}

locals {
  shim_oauth_ops = local.shim_enabled ? {
    register  = { method = "POST", url = "/register" }
    authorize = { method = "GET", url = "/authorize" }
    callback  = { method = "GET", url = "/callback" }
    consent   = { method = "POST", url = "/consent" }
    token     = { method = "POST", url = "/token" }
  } : {}
}

resource "azurerm_api_management_api_operation" "shim_oauth" {
  for_each            = local.shim_oauth_ops
  operation_id        = "shim-oauth-${each.key}"
  api_name            = azurerm_api_management_api.shim_oauth[0].name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  display_name        = "shim-oauth-${each.key}"
  method              = each.value.method
  url_template        = each.value.url
}

resource "azurerm_api_management_api_operation_policy" "shim_oauth" {
  for_each            = local.shim_oauth_ops
  api_name            = azurerm_api_management_api.shim_oauth[0].name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.shim_oauth[each.key].operation_id
  xml_content = templatefile("${path.module}/templates/pol-shim-public.xml.tftpl", {
    calls = each.key == "register" || each.key == "token" ? var.rate_limit_ingest : var.rate_limit_retrieve
  })
}

# --- Discovery documents the shim itself must serve (unlike WorkOS, the shim IS the
#     authorization server) ------------------------------------------------------------
resource "azurerm_api_management_api_operation" "shim_oauth_prm" {
  count               = local.shim_enabled ? 1 : 0
  operation_id        = "shim-oauth-protected-resource"
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  display_name        = "OAuth Protected Resource Metadata (Entra shim)"
  method              = "GET"
  url_template        = "/.well-known/oauth-protected-resource"
}

resource "azurerm_api_management_api_operation_policy" "shim_oauth_prm" {
  count               = local.shim_enabled ? 1 : 0
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.shim_oauth_prm[0].operation_id
  xml_content = templatefile("${path.module}/templates/pol-oauth-protected-resource.xml.tftpl", {
    resource              = azurerm_api_management.apim.gateway_url
    authorization_servers = local.shim_issuer
  })
}

resource "azurerm_api_management_api_operation" "shim_oauth_as_metadata" {
  count               = local.shim_enabled ? 1 : 0
  operation_id        = "shim-oauth-authorization-server"
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  display_name        = "OAuth Authorization Server Metadata (Entra shim)"
  method              = "GET"
  # RFC 8414 §3.1: since the issuer (local.shim_issuer) has a path component
  # ("/shim-oauth"), the well-known suffix must be INSERTED between host and path, not
  # appended after the full issuer URL — i.e. this exact location, not
  # "/shim-oauth/.well-known/..." and not the bare "/.well-known/...". A real login
  # attempt 404'd here before this fix (client correctly requested the spec location;
  # this operation was registered at the wrong one).
  url_template = "/.well-known/oauth-authorization-server/shim-oauth"
}

resource "azurerm_api_management_api_operation_policy" "shim_oauth_as_metadata" {
  count               = local.shim_enabled ? 1 : 0
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.shim_oauth_as_metadata[0].operation_id
  xml_content = templatefile("${path.module}/templates/pol-oauth-authorization-server.xml.tftpl", {
    issuer                 = local.shim_issuer
    authorization_endpoint = "${local.shim_issuer}/authorize"
    token_endpoint         = "${local.shim_issuer}/token"
    registration_endpoint  = "${local.shim_issuer}/register"
  })
}

# --- APIM: admin-only revoke endpoints, gated by a subscription key -----------------
resource "azurerm_api_management_api" "shim_admin" {
  count                 = local.shim_enabled ? 1 : 0
  name                  = "shim-admin-api"
  resource_group_name   = azurerm_resource_group.rg.name
  api_management_name   = azurerm_api_management.apim.name
  revision              = "1"
  display_name          = "Entra DCR Shim Admin"
  path                  = "shim-admin"
  protocols             = ["https"]
  subscription_required = true # caller must present the subscription key below
  service_url           = "https://${azurerm_container_app.entra_shim[0].ingress[0].fqdn}"
}

resource "azurerm_api_management_product" "shim_admin" {
  count                 = local.shim_enabled ? 1 : 0
  product_id            = "shim-admin-product"
  api_management_name   = azurerm_api_management.apim.name
  resource_group_name   = azurerm_resource_group.rg.name
  display_name          = "Entra Shim Admin"
  subscription_required = true
  approval_required     = false
  published             = true
}

resource "azurerm_api_management_product_api" "shim_admin" {
  count               = local.shim_enabled ? 1 : 0
  api_name            = azurerm_api_management_api.shim_admin[0].name
  product_id          = azurerm_api_management_product.shim_admin[0].product_id
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
}

# Whoever runs the offboarding/deprovision script (§9) needs this key — retrieve via
# `terraform output entra_shim_admin_subscription_key` (sensitive, not printed by default).
resource "azurerm_api_management_subscription" "shim_admin" {
  count               = local.shim_enabled ? 1 : 0
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  product_id          = azurerm_api_management_product.shim_admin[0].id
  display_name        = "shim-admin-script"
  state               = "active"
}

locals {
  shim_admin_ops = local.shim_enabled ? {
    revoke_device = { method = "POST", url = "/admin/revoke-device" }
    revoke_user   = { method = "POST", url = "/admin/revoke-user" }
  } : {}
}

resource "azurerm_api_management_api_operation" "shim_admin" {
  for_each            = local.shim_admin_ops
  operation_id        = "shim-admin-${each.key}"
  api_name            = azurerm_api_management_api.shim_admin[0].name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  display_name        = "shim-admin-${each.key}"
  method              = each.value.method
  url_template        = each.value.url
}

resource "azurerm_api_management_api_operation_policy" "shim_admin" {
  for_each            = local.shim_admin_ops
  api_name            = azurerm_api_management_api.shim_admin[0].name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.shim_admin[each.key].operation_id
  xml_content = templatefile("${path.module}/templates/pol-shim-admin.xml.tftpl", {
    admin_secret_named_value = azurerm_api_management_named_value.shim_admin_secret[0].name
  })
}
