resource "random_password" "weaviate" {
  length  = 40
  special = false
}

resource "azurerm_key_vault" "kv" {
  name                       = "${var.prefix}kv${local.suffix}" # <=24 chars
  location                   = azurerm_resource_group.rg.location
  resource_group_name        = azurerm_resource_group.rg.name
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  tags                       = var.tags
}

resource "azurerm_role_assignment" "deployer_kv" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_role_assignment" "mcp_kv" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.mcp.principal_id
}

resource "time_sleep" "kv_rbac" {
  depends_on      = [azurerm_role_assignment.deployer_kv]
  create_duration = "60s" # let RBAC propagate before writing the secret
}

resource "azurerm_key_vault_secret" "weaviate_key" {
  name         = "weaviate-api-key"
  value        = random_password.weaviate.result
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [time_sleep.kv_rbac]
}

# Only created when a key is supplied (Key Vault rejects an empty value), so the
# "fake" provider still deploys. mcp.tf has a precondition tying the two together.
resource "azurerm_key_vault_secret" "jina_key" {
  count        = var.jina_api_key == "" ? 0 : 1
  name         = "jina-api-key"
  value        = var.jina_api_key
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [time_sleep.kv_rbac]
}
