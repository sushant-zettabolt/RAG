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
  ops = {
    retrieve = { method = "POST", url = "/retrieve" }
    ingest   = { method = "POST", url = "/ingest" }
    public   = { method = "POST", url = "/public" }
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

resource "azurerm_api_management_api_operation_policy" "retrieve" {
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.op["retrieve"].operation_id
  xml_content = templatefile("${path.module}/templates/pol-retrieve.xml.tftpl", {
    tenant_id  = data.azurerm_client_config.current.tenant_id
    api_app_id = azuread_application.api.client_id
    calls      = var.rate_limit_retrieve
  })
}

resource "azurerm_api_management_api_operation_policy" "ingest" {
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.op["ingest"].operation_id
  xml_content = templatefile("${path.module}/templates/pol-ingest.xml.tftpl", {
    tenant_id  = data.azurerm_client_config.current.tenant_id
    api_app_id = azuread_application.api.client_id
    calls      = var.rate_limit_ingest
  })
}

resource "azurerm_api_management_api_operation_policy" "public" {
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.op["public"].operation_id
  xml_content = templatefile("${path.module}/templates/pol-public.xml.tftpl", {
    calls = var.rate_limit_public
  })
}
