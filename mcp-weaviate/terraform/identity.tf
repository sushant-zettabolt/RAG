resource "random_uuid" "ingest_role" {}

resource "azuread_application" "api" {
  display_name            = "${var.prefix}-api"
  sign_in_audience        = "AzureADMyOrg"
  group_membership_claims = ["SecurityGroup"]

  app_role {
    allowed_member_types = ["User", "Application"]
    description          = "Permission to ingest documents into the vector DB"
    display_name         = "Ingest.Write"
    enabled              = true
    id                   = random_uuid.ingest_role.result
    value                = "Ingest.Write"
  }
}

resource "azuread_application_identifier_uri" "api" {
  application_id = azuread_application.api.id
  identifier_uri = "api://${azuread_application.api.client_id}"
}

resource "azuread_service_principal" "api" {
  client_id = azuread_application.api.client_id
}

resource "azurerm_user_assigned_identity" "mcp" {
  name                = "${var.prefix}-mcp-mi"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
}
