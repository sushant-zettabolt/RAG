# ---------------------------------------------------------------------------
# ONE PLACE for all Azure configuration. Edit values here only.
# Cost notes are indicative ballparks (early-2026, USD) — verify for your region.
# ---------------------------------------------------------------------------
prefix   = "mcpwv"        # 3-10 lowercase alnum; used in all resource names
location = "centralindia" # your Azure region (INR billing in India)
tags     = { project = "mcp-weaviate", env = "devtest" }

# --- Networking ---
vnet_cidr            = "10.40.0.0/16"
subnet_aca_cidr      = "10.40.2.0/23" # Container Apps needs /23+
subnet_weaviate_cidr = "10.40.4.0/24"
subnet_pep_cidr      = "10.40.5.0/24"
weaviate_private_ip  = "10.40.4.10" # static; MCP connects here

# --- Weaviate VM + volume ---  💰 VM runs 24/7; disk billed by size
weaviate_vm_size = "Standard_D2s_v5" # dev: "Standard_B2s". 💰 D2s_v5 ~$70-100/mo, B2s ~$30/mo
weaviate_disk_gb = 128               # 💰 Premium SSD P10 128GB ~$20/mo (by provisioned size)
weaviate_image   = "cr.weaviate.io/semitechnologies/weaviate:1.27.0"

# --- MCP compute ---  💰 consumption; scale-to-zero possible in dev
mcp_min_replicas = 1 # set 0 in dev to cut idle cost
mcp_max_replicas = 10
mcp_image_tag    = "v1"

# --- Embeddings ---
# The MCP tools embed the caller's query at request time, so the service needs a
# provider in Azure. Ingested vectors MUST come from this same model and width.
# The API key is deliberately NOT here — this file is committed to git. Export it:
#   export TF_VAR_jina_api_key='jina_...'
embedding_provider = "jina" # "fake" deploys without a key but is not a real embedder
embedding_model    = "jina-embeddings-v3"
embedding_dim      = 1024 # must match the model; changing it invalidates existing data

# --- API Management ---  💰 BIGGEST fixed cost
apim_sku             = "Developer_1" # 💰 ~$50/mo, NO SLA. Prod: "Premium_1" ~$2,800+/mo
apim_publisher_name  = "MCP-Weaviate"
apim_publisher_email = "you@example.com" # << CHANGE

# --- Per-group tools (image_spec.png §5) ---
# One /mcp/<group>/ mount + single-tool MCP server + APIM operation set + 401/403 policy
# per name here. Also the securityGroups documents are tagged with and the Entra groups
# created in identity.tf. Add a name and the whole surface expands from this one list.
security_groups = ["UG1", "UG2", "UG3", "UG4"]

# --- Per-endpoint rate limits (calls per 60s) ---
rate_limit_retrieve = 100 # each /mcp/<group>/ WITH a valid token, per user
rate_limit_ingest   = 20  # authenticated + Ingest.Write, per user
rate_limit_public   = 10  # /mcp/public/ with NO token (anonymous), per IP (stricter)

# --- Network posture toggle ---
# false (default) = dev/test: APIM Developer + MCP externally reachable so a single
#                   `terraform apply` works out of the box. Weaviate stays PRIVATE.
# true            = prod: internal-only MCP; REQUIRES apim_sku Premium_1 (VNet injection).
private_networking = false

# --- Optional extras ---  💰
enable_front_door          = false # 💰 Standard ~$35/mo + usage
enable_kv_private_endpoint = false # 💰 ~$8/mo (PE + DNS zone)
log_retention_days         = 30    # 💰 controls Log Analytics ingestion cost

# --- Cost guardrail (budget + email alerts) ---  💰 free
budget_amount         = 300                    # your monthly ceiling in billing currency
budget_start_date     = "2026-07-01T00:00:00Z" # first of a month, RFC3339
budget_contact_emails = ["you@example.com"]    # << CHANGE

# --- MCP Authorization (WorkOS AuthKit) — Path B, POC/staging ---
# Confirmed 2026-07-21 against a real decoded token (WORKOS-SETUP.md step 8):
# WorkOS emits `role`/`roles` claims holding a role SLUG, not a `groups` array.
workos_issuer      = "https://spirited-flight-80-staging.authkit.app"
workos_audience    = "https://mcpwv-apim-6a0bfc.azure-api.net" # = apim_gateway_url output; must match the "MCP resource indicator" set in WorkOS Connect → Configuration
oauth_groups_claim = "roles"
