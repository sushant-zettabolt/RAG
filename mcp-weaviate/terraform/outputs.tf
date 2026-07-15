output "resource_group" { value = azurerm_resource_group.rg.name }
output "apim_gateway_url" { value = azurerm_api_management.apim.gateway_url }
output "mcp_fqdn" { value = azurerm_container_app.mcp.ingress[0].fqdn }
output "weaviate_private_ip" { value = var.weaviate_private_ip }
output "key_vault_name" { value = azurerm_key_vault.kv.name }
output "api_app_id" { value = azuread_application.api.client_id }
# name => Entra object ID. Assign users to these groups in Entra to grant retrieval access.
output "security_group_ids" {
  value = { for name, g in azuread_group.security : name => g.object_id }
}
output "weaviate_api_key" {
  value     = random_password.weaviate.result
  sensitive = true
}
output "vm_ssh_private_key" {
  value     = tls_private_key.vm.private_key_pem
  sensitive = true
}
