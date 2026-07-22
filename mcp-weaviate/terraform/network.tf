resource "azurerm_virtual_network" "vnet" {
  name                = "${var.prefix}-vnet"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  address_space       = [var.vnet_cidr]
  tags                = var.tags
}

resource "azurerm_subnet" "aca" {
  name                 = "snet-aca"
  resource_group_name  = azurerm_resource_group.rg.name
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [var.subnet_aca_cidr]

  # Required for azurerm_container_app_environment.cae's infrastructure_subnet_id —
  # Azure rejects the Managed Environment otherwise with ManagedEnvironmentSubnetDelegationError.
  delegation {
    name = "aca-delegation"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "weaviate" {
  name                 = "snet-weaviate"
  resource_group_name  = azurerm_resource_group.rg.name
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [var.subnet_weaviate_cidr]
}

# Delegated subnet for the entra-shim's Postgres Flexible Server (device registry —
# DESIGN-oauth-entra-dcr-shim.md §6/§11 item 3). VNet-integrated rather than public, so
# the DB holding envelope-encrypted refresh tokens for the whole org is never internet
# reachable — only the shim container (same VNet) can reach it.
resource "azurerm_subnet" "shim_db" {
  count                = var.entra_dcr_shim_enabled ? 1 : 0
  name                 = "snet-shim-db"
  resource_group_name  = azurerm_resource_group.rg.name
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [var.subnet_shim_db_cidr]

  delegation {
    name = "shim-db-delegation"
    service_delegation {
      name    = "Microsoft.DBforPostgreSQL/flexibleServers"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "pep" {
  name                              = "snet-pep"
  resource_group_name               = azurerm_resource_group.rg.name
  virtual_network_name              = azurerm_virtual_network.vnet.name
  address_prefixes                  = [var.subnet_pep_cidr]
  private_endpoint_network_policies = "Disabled"
}

resource "azurerm_network_security_group" "weaviate" {
  name                = "${var.prefix}-nsg-weaviate"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name

  security_rule {
    name                       = "allow-mcp-weaviate"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_address_prefix      = var.subnet_aca_cidr
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_ranges    = ["8080", "50051"]
  }
  security_rule {
    name                       = "deny-all-inbound"
    priority                   = 4096
    direction                  = "Inbound"
    access                     = "Deny"
    protocol                   = "*"
    source_address_prefix      = "*"
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_range     = "*"
  }
  tags = var.tags
}

resource "azurerm_subnet_network_security_group_association" "weaviate" {
  subnet_id                 = azurerm_subnet.weaviate.id
  network_security_group_id = azurerm_network_security_group.weaviate.id
}
