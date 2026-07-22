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
# Bump whenever mcp/app/*.py changes — acr.tf's build_push only re-triggers on this tag
# or a Dockerfile change, not on source edits. v2: richer per-domain seed content and
# tool descriptions generated from topics.py (including the public tool, which
# previously described only its access semantics and never its content). v3: descriptions
# now name the ORGANIZATION and assert authority — without that, an agent answered
# product/pricing questions from `cat CLAUDE.md` or a web search instead of calling the
# tool at all (observed live; retrieval was fine, routing was losing).
mcp_image_tag = "v3"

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
apim_publisher_email = "stpauljackson3@gmail.com"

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
budget_contact_emails = ["stpauljackson3@gmail.com"]

# --- MCP Authorization (WorkOS AuthKit) — Path B, POC/staging ---
# Left blank: Path C (Entra DCR shim, below) is what's being deployed now. These are
# kept as comments, not deleted, since the WorkOS Terraform (oauth.tf) is still intact
# and this is how you'd switch back — see DEPLOY-AND-TEST.md Path C step 7 (rollback).
# workos_issuer      = "https://spirited-flight-80-staging.authkit.app"
# workos_audience    = "https://mcpwv-apim-6a0bfc.azure-api.net"
# oauth_groups_claim = "roles"
workos_issuer = "" # MUST be empty — mutually exclusive with entra_dcr_shim_enabled below

# --- MCP Authorization (self-hosted Entra DCR shim) — Path C ---
# See DESIGN-oauth-entra-dcr-shim.md + DEPLOY-AND-TEST.md Path C.
entra_dcr_shim_enabled = true
# Bump this whenever entra-shim/app/*.py changes — the build is only re-triggered by a
# tag or Dockerfile change (entra_shim.tf's terraform_data.shim_build_push), not by
# source file edits alone. v2: fixes redirect_uri validation to accept `localhost`
# (Claude Code's real MCP client uses it, not an IP literal — confirmed live 2026-07-22).
# v3: (a) extract_claims audience — v2.0 tokens carry the bare app ID as `aud`, not
# `api://<id>` (hit live, right after the issuer fix forced v2 tokens); (b) /token now
# accepts form-urlencoded per RFC 6749, which is what real OAuth clients send — was
# JSON-only; (c) consent form posts to the absolute APIM URL, not root-relative
# "/consent" which would miss the /shim-oauth prefix; (d) /authorize allows any
# loopback port per RFC 8252 §7.3 (client callback ports are ephemeral); (e) missing
# refresh_token from Entra now fails diagnosably instead of KeyError->500.
# (b)-(e) caught by a full pipeline trace BEFORE burning live login attempts on them.
entra_shim_image_tag = "v3"
