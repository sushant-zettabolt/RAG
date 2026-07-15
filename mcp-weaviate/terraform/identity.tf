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

# The security groups documents are tagged with. Creating them here is what makes the
# demo reproducible in a fresh tenant — assign users to them in Entra afterwards.
# group_membership_claims above puts each group's OBJECT ID (not its name) in the JWT,
# so GROUP_MAP (mcp.tf) maps the IDs back to the names used in securityGroups.
resource "azuread_group" "security" {
  for_each         = toset(var.security_groups)
  display_name     = "${var.prefix}-${each.value}"
  security_enabled = true
}

resource "azurerm_user_assigned_identity" "mcp" {
  name                = "${var.prefix}-mcp-mi"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
}
