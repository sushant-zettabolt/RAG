# ---------------------------------------------------------------------------
# MCP Authorization (OAuth) — WorkOS AuthKit as the authorization server.
#
# See DESIGN-oauth-workos.md. This file is Phase 1 only: the RFC 9728
# protected-resource metadata endpoint, which is correct regardless of the exact
# WorkOS claim shape. It tells an MCP client (Claude) which authorization server to
# log in through. The per-group validate-jwt switch to WorkOS is Phase 2, pinned by a
# decoded token from the POC — deliberately NOT guessed here.
#
# Everything is gated on var.workos_issuer being set, so the default (empty) deploy is
# byte-identical to today and nothing OAuth-related is created until you opt in.
# ---------------------------------------------------------------------------
locals {
  oauth_enabled = var.workos_issuer != ""
}

# GET /.well-known/oauth-protected-resource — anonymous discovery document (RFC 9728).
resource "azurerm_api_management_api_operation" "oauth_prm" {
  count               = local.oauth_enabled ? 1 : 0
  operation_id        = "oauth-protected-resource"
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  display_name        = "OAuth Protected Resource Metadata"
  method              = "GET"
  url_template        = "/.well-known/oauth-protected-resource"
}

resource "azurerm_api_management_api_operation_policy" "oauth_prm" {
  count               = local.oauth_enabled ? 1 : 0
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.oauth_prm[0].operation_id
  xml_content = templatefile("${path.module}/templates/pol-oauth-protected-resource.xml.tftpl", {
    resource              = azurerm_api_management.apim.gateway_url
    authorization_servers = var.workos_issuer
  })
}
