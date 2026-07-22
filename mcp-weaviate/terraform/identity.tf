resource "random_uuid" "ingest_role" {}

# One App Role per security group, only when the Entra DCR shim replaces WorkOS
# (DESIGN-oauth-entra-dcr-shim.md §3, §9). App Roles produce a `roles` claim with plain
# string values (e.g. literal "UG1") — unlike group_membership_claims below (GUIDs, and
# a ~200-group cliff), and this survives the resource-app/client-app split the shim
# introduces (confirmed via Microsoft docs + damienbod.com). Assignment is per-user
# (POST /users/{id}/appRoleAssignments, §9), not per-group — no P1/Premium licensing
# needed, deliberately, to stay on Free tier.
resource "random_uuid" "app_role" {
  for_each = var.entra_dcr_shim_enabled ? toset(var.security_groups) : toset([])
}

# The shim's own custom delegated scope — what the static upstream client app requests
# access to (identity.tf's azuread_application.shim_upstream, in entra_shim.tf). The
# App Role assignment above is what actually lands in the `roles` claim; this scope is
# what lets Entra's consent screen show up at all for that client (§5's "Entra's own
# consent, once per user, ever").
resource "random_uuid" "shim_access_scope" {
  count = var.entra_dcr_shim_enabled ? 1 : 0
}

resource "azuread_application" "api" {
  display_name            = "${var.prefix}-api"
  sign_in_audience        = "AzureADMyOrg"
  group_membership_claims = ["SecurityGroup"]

  app_role {
    allowed_member_types = ["User", "Application"]
    description          = "Permission to ingest documents into the vector DB"
    display_name         = "Ingest.Write"
    enabled              = true
    id                   = random_uuid.ingest_role.result
    value                = "Ingest.Write"
  }

  dynamic "app_role" {
    for_each = var.entra_dcr_shim_enabled ? var.security_groups : []
    content {
      allowed_member_types = ["User"]
      description          = "Access to the ${app_role.value} retrieval mount via the Entra DCR shim"
      display_name         = app_role.value
      enabled              = true
      id                   = random_uuid.app_role[app_role.value].result
      value                = app_role.value
    }
  }

  dynamic "api" {
    for_each = var.entra_dcr_shim_enabled ? [1] : []
    content {
      # Without this, Entra issues v1.0-format access tokens for this custom API by
      # default (accessTokenAcceptedVersion defaults to null/v1 even though /authorize
      # and /token go through the v2.0 endpoint) — issuer would be
      # "https://sts.windows.net/<tenant>/", not "https://login.microsoftonline.com/
      # <tenant>/v2.0" as entra_client.py's extract_claims expects. Hit live 2026-07-22:
      # a real login succeeded all the way through Entra and the token exchange, then
      # 500'd on jwt.InvalidIssuerError at claims extraction. Forcing v2 here keeps the
      # issuer consistent with what the code validates against.
      requested_access_token_version = 2
      oauth2_permission_scope {
        admin_consent_description  = "Allow the app to access MCP Weaviate as the signed-in user"
        admin_consent_display_name = "Access MCP Weaviate"
        id                         = random_uuid.shim_access_scope[0].result
        type                       = "User"
        user_consent_description   = "Allow this app to access MCP Weaviate on your behalf"
        user_consent_display_name  = "Access MCP Weaviate"
        value                      = "access_as_user"
        enabled                    = true
      }
    }
  }

  lifecycle {
    # identifier_uris is owned by the separate azuread_application_identifier_uri.api
    # resource below (worked around here because a resource can't self-reference its
    # own client_id to build "api://<client_id>" inline). Without this, this resource
    # periodically reconciles identifier_uris back to what ITS OWN block declares
    # (nothing) and plans to strip the URI the shim's OAuth scope depends on — caught
    # live 2026-07-22 in a real `terraform plan`, before it could be applied.
    ignore_changes = [identifier_uris]
  }
}

resource "azuread_application_identifier_uri" "api" {
  application_id = azuread_application.api.id
  identifier_uri = "api://${azuread_application.api.client_id}"
}

resource "azuread_service_principal" "api" {
  client_id = azuread_application.api.client_id
}

# Let the Azure CLI mint tokens for this API without an interactive consent prompt.
#
# Seeding (mcp/app/seed.py) and any manual `/ingest` call get their bearer token from
# `az account get-access-token --resource api://<api_app_id>`. Without pre-authorization
# that fails with AADSTS65001 ("the user or administrator has not consented to use the
# application with ID 04b07795-... named 'Microsoft Azure CLI'") — hit live 2026-07-22
# while validating the seeding path. The documented workaround is an interactive
# `az login --scope api://<id>/.default`, which works but is a manual step every operator
# would rediscover the hard way; pre-authorizing here makes it reproducible instead.
#
# 04b07795-8ddb-461a-bbee-02f9e1bf7b46 is Microsoft's fixed, well-known Azure CLI client
# ID — identical in every tenant. This grants the CLI only the delegated access_as_user
# scope, so it can obtain a token AS the signed-in user; it confers no permission by
# itself. What the token may actually do is still decided by that user's App Role
# assignments (Ingest.Write for /ingest, UG1..UG4 for retrieval).
resource "azuread_application_pre_authorized" "azure_cli" {
  count                = var.entra_dcr_shim_enabled ? 1 : 0
  application_id       = azuread_application.api.id
  authorized_client_id = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
  permission_ids       = [random_uuid.shim_access_scope[0].result]
}

# The security groups documents are tagged with. Creating them here is what makes the
# demo reproducible in a fresh tenant — assign users to them in Entra afterwards.
# group_membership_claims above puts each group's OBJECT ID (not its name) in the JWT,
# so GROUP_MAP (mcp.tf) maps the IDs back to the names used in securityGroups.
resource "azuread_group" "security" {
  for_each         = toset(var.security_groups)
  display_name     = "${var.prefix}-${each.value}"
  security_enabled = true
}

resource "azurerm_user_assigned_identity" "mcp" {
  name                = "${var.prefix}-mcp-mi"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
}
