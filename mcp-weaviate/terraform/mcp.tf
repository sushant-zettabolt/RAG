resource "azurerm_container_app_environment" "cae" {
  name                           = "${var.prefix}-cae"
  location                       = azurerm_resource_group.rg.location
  resource_group_name            = azurerm_resource_group.rg.name
  log_analytics_workspace_id     = azurerm_log_analytics_workspace.law.id
  infrastructure_subnet_id       = azurerm_subnet.aca.id
  internal_load_balancer_enabled = var.private_networking
  tags                           = var.tags
}

resource "azurerm_container_app" "mcp" {
  name                         = "${var.prefix}-mcp"
  container_app_environment_id = azurerm_container_app_environment.cae.id
  resource_group_name          = azurerm_resource_group.rg.name
  revision_mode                = "Single"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.mcp.id]
  }

  registry {
    server   = azurerm_container_registry.acr.login_server
    identity = azurerm_user_assigned_identity.mcp.id
  }

  secret {
    name                = "weaviate-key"
    identity            = azurerm_user_assigned_identity.mcp.id
    key_vault_secret_id = azurerm_key_vault_secret.weaviate_key.versionless_id
  }

  ingress {
    external_enabled = !var.private_networking
    target_port      = 8090
    transport        = "http"
    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    min_replicas = var.mcp_min_replicas
    max_replicas = var.mcp_max_replicas
    container {
      name   = "mcp"
      image  = "${azurerm_container_registry.acr.login_server}/mcp-service:${var.mcp_image_tag}"
      cpu    = 0.5
      memory = "1Gi"
      env {
        name  = "WEAVIATE_HOST"
        value = var.weaviate_private_ip
      }
      env {
        name  = "WEAVIATE_HTTP_PORT"
        value = "8080"
      }
      env {
        name  = "WEAVIATE_GRPC_PORT"
        value = "50051"
      }
      env {
        name        = "WEAVIATE_API_KEY"
        secret_name = "weaviate-key"
      }
      env {
        name  = "APPLICATIONINSIGHTS_CONNECTION_STRING"
        value = azurerm_application_insights.appi.connection_string
      }
      # Maps the Entra group object IDs APIM puts in X-Auth-Groups onto the names
      # documents are tagged with. Set => only these IDs are honored, so a group name
      # sent straight to the container app (bypassing APIM) is dropped, not trusted.
      env {
        name  = "GROUP_MAP"
        value = join(",", [for name, g in azuread_group.security : "${g.object_id}=${name}"])
      }
    }
  }

  depends_on = [
    terraform_data.build_push,
    azurerm_role_assignment.mcp_acrpull,
    azurerm_role_assignment.mcp_kv,
  ]
}
