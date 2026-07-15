resource "azurerm_cdn_frontdoor_profile" "afd" {
  count               = var.enable_front_door ? 1 : 0
  name                = "${var.prefix}-afd"
  resource_group_name = azurerm_resource_group.rg.name
  sku_name            = "Standard_AzureFrontDoor"
  tags                = var.tags
}
# NOTE: add endpoint/origin-group/origin/route resources pointing origin host to
# "${azurerm_api_management.apim.name}.azure-api.net" when enable_front_door = true.
# Left minimal on purpose to keep the default (disabled) deploy lean.
