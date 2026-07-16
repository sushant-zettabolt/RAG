resource "azurerm_api_management" "apim" {
  name                = "${var.prefix}-apim-${local.suffix}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  publisher_name      = var.apim_publisher_name
  publisher_email     = var.apim_publisher_email
  sku_name            = var.apim_sku # Developer_1 (dev) or Premium_1 (prod, VNet)
  tags                = var.tags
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

  ops = merge(
    # The one retrieval endpoint. Auth is optional here (see pol-mcp): a token gets
    # role-based search, no token gets public-only. Both tools live on this route.
    { for m in local.mcp_methods : "mcp-${lower(m)}" => {
      method = m, url = "/mcp/", policy = "mcp"
    } },
    # The one non-MCP door: ingest takes pre-computed vectors over REST.
    { ingest = { method = "POST", url = "/ingest", policy = "ingest" } },
  )

  policy_vars = {
    mcp = {
      tenant_id  = data.azurerm_client_config.current.tenant_id
      api_app_id = azuread_application.api.client_id
      # Two limits in one policy: authenticated calls are counted per user, anonymous
      # calls per IP on a stricter number (see the <choose> in pol-mcp).
      retrieve_calls = var.rate_limit_retrieve
      public_calls   = var.rate_limit_public
    }
    ingest = {
      tenant_id  = data.azurerm_client_config.current.tenant_id
      api_app_id = azuread_application.api.client_id
      calls      = var.rate_limit_ingest
    }
  }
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
    local.policy_vars[each.value.policy],
  )
}
