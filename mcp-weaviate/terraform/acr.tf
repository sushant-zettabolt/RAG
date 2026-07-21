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

# Build & push the MCP image into ACR during apply. ACR Tasks (the remote `az acr build`
# service) is disabled on free-trial subscriptions as an anti-abuse restriction, so this
# builds locally with Docker instead and pushes via `az acr login` (uses the logged-in az
# CLI's own credentials — admin_enabled stays false, no stored registry password).
resource "terraform_data" "build_push" {
  triggers_replace = [var.mcp_image_tag, filemd5("${path.module}/../mcp/Dockerfile")]
  provisioner "local-exec" {
    command = <<-EOT
      set -e
      az acr login --name ${azurerm_container_registry.acr.name}
      docker build -t ${azurerm_container_registry.acr.login_server}/mcp-service:${var.mcp_image_tag} ${path.module}/../mcp
      docker push ${azurerm_container_registry.acr.login_server}/mcp-service:${var.mcp_image_tag}
    EOT
  }
  depends_on = [azurerm_container_registry.acr]
}
