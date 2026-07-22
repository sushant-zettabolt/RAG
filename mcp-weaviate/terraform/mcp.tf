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

  dynamic "secret" {
    for_each = var.jina_api_key == "" ? [] : [1]
    content {
      name                = "jina-key"
      identity            = azurerm_user_assigned_identity.mcp.id
      key_vault_secret_id = azurerm_key_vault_secret.jina_key[0].versionless_id
    }
  }

  ingress {
    external_enabled = !var.private_networking
    target_port      = 8090
    transport        = "http"

    # Without this the container app is on the public internet and APIM — which
    # validates the JWT and derives X-Auth-Groups — can simply be skipped. Group
    # object IDs are not secrets (terraform output prints them), so GROUP_MAP alone
    # would not stop a direct caller from asserting one. An Allow list denies
    # everything else, so APIM becomes the only way in.
    # Not needed when private_networking = true: ingress is internal already.
    dynamic "ip_security_restriction" {
      for_each = var.private_networking ? [] : azurerm_api_management.apim.public_ip_addresses
      content {
        name             = "allow-apim-${ip_security_restriction.key}"
        action           = "Allow"
        ip_address_range = "${ip_security_restriction.value}/32"
        description      = "APIM gateway is the only permitted caller"
      }
    }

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
      #
      # Cleared when WorkOS OR the Entra DCR shim is on: both carry group/role NAMES
      # (WorkOS via role slugs today; the shim's introspection response via App Role
      # values — see DESIGN-oauth-entra-dcr-shim.md §3/§7), and APIM forwards those
      # names in X-Auth-Groups. With a GUID->name map still set, resolve_groups would
      # treat a name as an unmapped key and DROP it, silently making every search return
      # []. Empty map => names pass through. See DESIGN-oauth-workos.md §6.
      env {
        name  = "GROUP_MAP"
        value = (local.oauth_enabled || local.shim_enabled) ? "" : join(",", [for name, g in azuread_group.security : "${g.object_id}=${name}"])
      }
      # The groups that each get their own /mcp/<group>/ mount + single-tool server.
      # Same source as GROUP_MAP and the APIM operations, so all three stay in lockstep:
      # add a name to var.security_groups and a mount, an op set, and a policy follow.
      env {
        name  = "MCP_GROUPS"
        value = join(",", var.security_groups)
      }
      # The MCP tools embed the caller's query at request time. Without these the
      # service defaults to jina with no key and every search 500s — the container
      # still reports healthy, so it fails only when someone tries to use it.
      env {
        name  = "EMBEDDING_PROVIDER"
        value = var.embedding_provider
      }
      env {
        name  = "EMBEDDING_MODEL"
        value = var.embedding_model
      }
      env {
        name  = "EMBEDDING_DIM"
        value = tostring(var.embedding_dim)
      }
      dynamic "env" {
        for_each = var.jina_api_key == "" ? [] : [1]
        content {
          name        = "JINA_API_KEY"
          secret_name = "jina-key"
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = var.embedding_provider != "jina" || var.jina_api_key != ""
      error_message = "embedding_provider = \"jina\" needs jina_api_key. Pass it as TF_VAR_jina_api_key (never in terraform.tfvars — that file is committed), or set embedding_provider = \"fake\"."
    }
  }

  depends_on = [
    terraform_data.build_push,
    azurerm_role_assignment.mcp_acrpull,
    azurerm_role_assignment.mcp_kv,
  ]
}
