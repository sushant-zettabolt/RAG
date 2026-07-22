resource "azurerm_api_management" "apim" {
  name                = "${var.prefix}-apim-${local.suffix}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  publisher_name      = var.apim_publisher_name
  publisher_email     = var.apim_publisher_email
  sku_name            = var.apim_sku # Developer_1 (dev) or Premium_1 (prod, VNet)
  tags                = var.tags

  # Needed only by the Entra DCR shim path (entra_shim.tf): lets APIM read the
  # introspect/admin shared secrets straight from Key Vault via named values, instead
  # of the secret ever being passed through a Terraform template variable. Harmless
  # and unused when entra_dcr_shim_enabled is false.
  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_api_management_api" "mcp" {
  name                  = "mcp-api"
  resource_group_name   = azurerm_resource_group.rg.name
  api_management_name   = azurerm_api_management.apim.name
  revision              = "1"
  display_name          = "MCP Weaviate API"
  path                  = ""
  protocols             = ["https"]
  subscription_required = false
  service_url           = "https://${azurerm_container_app.mcp.ingress[0].fqdn}"
}

locals {
  # MCP Streamable HTTP is not one POST endpoint: the client POSTs JSON-RPC, opens the
  # server->client stream with GET, and ends the session with DELETE. All three need
  # routing and the same policy, or the transport half-works.
  mcp_methods = ["POST", "GET", "DELETE"]

  # One retrieval mount per security group, each with its OWN 401/403 gate. Auth is
  # MANDATORY here (unlike the old single /mcp/): a missing token is 401, and a token
  # whose groups claim lacks THIS group is 403.
  #
  # Three auth variants (mutually exclusive — entra_shim.tf's precondition enforces
  # entra_dcr_shim_enabled and workos_issuer can't both be set):
  #   * neither on         -> pol-group: validate an ENTRA token, check the group's object-ID GUID.
  #   * workos_issuer set  -> pol-group-workos: validate a WORKOS token, check the group NAME.
  #   * entra shim enabled -> pol-group-entra-shim: no local JWT validation at all — the
  #                           bearer token is OPAQUE, so APIM calls the shim's own
  #                           /introspect on every request instead. See
  #                           DESIGN-oauth-entra-dcr-shim.md §6/§7.
  # local.oauth_enabled (WorkOS) is defined in oauth.tf; local.shim_enabled (Entra shim)
  # is defined in entra_shim.tf.
  group_ops = {
    for pair in setproduct(var.security_groups, local.mcp_methods) :
    "mcp-${lower(pair[0])}-${lower(pair[1])}" => {
      method = pair[1]
      url    = "/mcp/${pair[0]}/"
      policy = local.oauth_enabled ? "group-workos" : (local.shim_enabled ? "group-entra-shim" : "group")
      vars = local.oauth_enabled ? {
        issuer       = var.workos_issuer
        audience     = var.workos_audience
        groups_claim = var.oauth_groups_claim
        role_slug    = lookup(var.workos_role_slugs, pair[0], "org-${lower(pair[0])}")
        calls        = var.rate_limit_retrieve
        prm_url      = "${azurerm_api_management.apim.gateway_url}/.well-known/oauth-protected-resource"
        } : (local.shim_enabled ? {
          introspect_url            = "https://${azurerm_container_app.entra_shim[0].ingress[0].fqdn}/introspect"
          shared_secret_named_value = azurerm_api_management_named_value.shim_introspect_secret[0].name
          introspect_cache_seconds  = 5 # DESIGN-oauth-entra-dcr-shim.md §6 decision: short TTL, not zero
          role_name                 = pair[0]
          calls                     = var.rate_limit_retrieve
          prm_url                   = "${azurerm_api_management.apim.gateway_url}/.well-known/oauth-protected-resource"
          } : {
          tenant_id       = data.azurerm_client_config.current.tenant_id
          api_app_id      = azuread_application.api.client_id
          group_object_id = azuread_group.security[pair[0]].object_id
          calls           = var.rate_limit_retrieve
      })
    }
  }

  # The public mount: no token at all, stricter per-IP limit plus a daily ceiling.
  public_ops = {
    for m in local.mcp_methods : "mcp-public-${lower(m)}" => {
      method = m
      url    = "/mcp/public/"
      policy = "public"
      vars   = { public_calls = var.rate_limit_public }
    }
  }

  # The one non-MCP door: ingest takes pre-computed vectors over REST.
  ingest_ops = {
    ingest = {
      method = "POST"
      url    = "/ingest"
      policy = "ingest"
      vars = {
        tenant_id  = data.azurerm_client_config.current.tenant_id
        api_app_id = azuread_application.api.client_id
        calls      = var.rate_limit_ingest
      }
    }
  }

  # (groups × 3 verbs) + (public × 3 verbs) + ingest. For 4 groups that is 16 ops.
  ops = merge(local.group_ops, local.public_ops, local.ingest_ops)
}

resource "azurerm_api_management_api_operation" "op" {
  for_each            = local.ops
  operation_id        = each.key
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  display_name        = each.key
  method              = each.value.method
  url_template        = each.value.url
}

resource "azurerm_api_management_api_operation_policy" "op" {
  for_each            = local.ops
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.op[each.key].operation_id
  xml_content = templatefile(
    "${path.module}/templates/pol-${each.value.policy}.xml.tftpl",
    each.value.vars,
  )
}
