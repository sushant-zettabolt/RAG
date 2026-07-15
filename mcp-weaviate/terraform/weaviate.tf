resource "tls_private_key" "vm" {
  algorithm = "RSA"
  rsa_bits  = 4096
}

resource "azurerm_network_interface" "weaviate" {
  name                = "${var.prefix}-weaviate-nic"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  ip_configuration {
    name                          = "internal"
    subnet_id                     = azurerm_subnet.weaviate.id
    private_ip_address_allocation = "Static"
    private_ip_address            = var.weaviate_private_ip
  }
}

resource "azurerm_managed_disk" "weaviate" {
  name                 = "${var.prefix}-weaviate-data"
  location             = azurerm_resource_group.rg.location
  resource_group_name  = azurerm_resource_group.rg.name
  storage_account_type = "Premium_LRS"
  create_option        = "Empty"
  disk_size_gb         = var.weaviate_disk_gb
}

resource "azurerm_linux_virtual_machine" "weaviate" {
  name                  = "${var.prefix}-weaviate-vm"
  resource_group_name   = azurerm_resource_group.rg.name
  location              = azurerm_resource_group.rg.location
  size                  = var.weaviate_vm_size
  admin_username        = "azureuser"
  network_interface_ids = [azurerm_network_interface.weaviate.id]

  admin_ssh_key {
    username   = "azureuser"
    public_key = tls_private_key.vm.public_key_openssh
  }
  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "Premium_LRS"
  }
  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = "latest"
  }
  custom_data = base64encode(templatefile("${path.module}/templates/weaviate-cloudinit.yaml.tftpl", {
    weaviate_key   = random_password.weaviate.result
    weaviate_image = var.weaviate_image
  }))
}

resource "azurerm_virtual_machine_data_disk_attachment" "weaviate" {
  managed_disk_id    = azurerm_managed_disk.weaviate.id
  virtual_machine_id = azurerm_linux_virtual_machine.weaviate.id
  lun                = 0
  caching            = "ReadWrite"
}
