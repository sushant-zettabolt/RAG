resource "azurerm_container_registry" "acr" {
  name                = "${var.prefix}acr${local.suffix}"
  resource_group_name = azurerm_resource_group.rg.name
  location            = azurerm_resource_group.rg.location
  sku                 = "Basic"
  admin_enabled       = false
  tags                = var.tags
}

resource "azurerm_role_assignment" "mcp_acrpull" {
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.mcp.principal_id
}

# Build & push the MCP image into ACR during apply (uses the logged-in az CLI).
resource "terraform_data" "build_push" {
  triggers_replace = [var.mcp_image_tag, filemd5("${path.module}/../mcp/Dockerfile")]
  provisioner "local-exec" {
    command = "az acr build --registry ${azurerm_container_registry.acr.name} --image mcp-service:${var.mcp_image_tag} ${path.module}/../mcp"
  }
  depends_on = [azurerm_container_registry.acr]
}
