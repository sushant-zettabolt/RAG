data "azurerm_client_config" "current" {}

resource "azurerm_resource_group" "rg" {
  name     = "${var.prefix}-rg"
  location = var.location
  tags     = var.tags
}

locals {
  suffix = substr(md5(azurerm_resource_group.rg.id), 0, 6)
}
