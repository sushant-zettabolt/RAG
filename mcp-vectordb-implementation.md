# Implementation Spec — Secure MCP + Weaviate (for Claude Code)

> ## ⚠️ SUPERSEDED — historical brief, do not build from this
>
> This is the **original brief** that produced the repo, kept for provenance. It no
> longer describes what `mcp-weaviate/` contains, and the file contents inlined below
> are **stale**. Do not follow the "build exactly this" instruction — doing so would
> reintroduce fixed bugs (among them an `/ingest` policy whose XML is malformed, so
> APIM rejects it and the `Ingest.Write` gate never applies).
>
> **The code is the source of truth.** For current design, read
> `mcp-vectordb-architecture.md`; for current usage, `mcp-weaviate/README.md`.
>
> What changed most since this was written:
> - It specifies REST `/retrieve` and `/public`. **Both are gone.** Retrieval is
>   MCP-only, on a single `/mcp/` endpoint where authentication is optional — a token
>   gets role-based results, no token gets public ones. `/ingest` and `/health` are
>   the only REST routes left.
> - It has no MCP protocol implementation at all — despite the name, it describes a
>   plain FastAPI service that no MCP client could connect to.
> - Queries are embedded server-side (Jina) rather than supplied as vectors by callers.
>
> **Read this together with `mcp-vectordb-architecture.md`.** That file is the design; this file *was* the build.

---

## 🤖 Instructions for Claude Code

Build the repository described below **exactly**, then:

1. **Get the LOCAL app working** and verify it: `make local-up` must bring up Weaviate + the MCP service in Docker, auto-create the schema, seed sample data, and pass the smoke test in “§9 Verify”. Fix anything needed to make this pass.
2. **Prepare — but DO NOT run — the Azure deployment.** Generate all Terraform so it is ready for the human to `terraform apply` manually. **Never run `terraform apply`, `make deploy`, or any command that creates cloud resources.** `terraform init`/`terraform validate`/`terraform fmt` are fine.
3. **Single command each:** `make deploy` (apply) and `make destroy` (destroy) are the only cloud entry points. Local is `make local-up` / `make local-down`.
4. **One place for config:** all Azure values live in `terraform/terraform.tfvars`; all local values live in `local/.env`. Do not scatter config elsewhere.
5. Keep every file’s content as specified. Where a value is a placeholder (emails, subscription), leave the placeholder and note it in the README.

Prerequisites the human will have installed: `terraform >= 1.6`, `docker` + `docker compose`, `az` CLI (logged in), `make`.

---

## 1. Repository Layout

```
mcp-weaviate/
├── README.md
├── Makefile
├── local/
│   ├── docker-compose.yml
│   └── .env                      # LOCAL config (single place) — from .env.example
│   └── .env.example
├── mcp/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py               # FastAPI: /retrieve /ingest /public /health
│       ├── weaviate_client.py    # connect + ensure schema (retry)
│       └── seed.py               # sample docs (public + group-restricted)
└── terraform/
    ├── providers.tf
    ├── variables.tf
    ├── terraform.tfvars          # ☑ SINGLE PLACE for all Azure config
    ├── main.tf                   # resource group + client config
    ├── monitoring.tf             # Log Analytics + App Insights
    ├── network.tf                # VNet + subnets + NSG
    ├── identity.tf               # Entra app + Ingest.Write role + user-assigned MI
    ├── keyvault.tf               # Key Vault + Weaviate key secret + RBAC
    ├── acr.tf                    # ACR + AcrPull + image build/push (via az)
    ├── weaviate.tf               # VM (no public IP) + Premium managed disk + cloud-init
    ├── mcp.tf                    # Container Apps env + MCP app
    ├── apim.tf                   # APIM + API + 3 operations + 3 policies
    ├── frontdoor.tf              # optional (count on var.enable_front_door)
    ├── budget.tf                 # cost budget + email alerts
    ├── outputs.tf
    └── templates/
        ├── weaviate-cloudinit.yaml.tftpl
        ├── pol-retrieve.xml.tftpl
        ├── pol-ingest.xml.tftpl
        └── pol-public.xml.tftpl
```

---

## 2. The Single Config Files

### `terraform/terraform.tfvars`  ← **edit only this for Azure**
Comments include indicative cost (USD, ballpark — verify in INR for your region).
```hcl
# ---------------------------------------------------------------------------
# ONE PLACE for all Azure configuration. Edit values here only.
# Cost notes are indicative ballparks (early-2026, USD) — verify for your region.
# ---------------------------------------------------------------------------
prefix   = "mcpwv"                 # 3-10 lowercase alnum; used in all resource names
location = "centralindia"          # your Azure region (INR billing in India)
tags     = { project = "mcp-weaviate", env = "devtest" }

# --- Networking ---
vnet_cidr            = "10.40.0.0/16"
subnet_aca_cidr      = "10.40.2.0/23"   # Container Apps needs /23+
subnet_weaviate_cidr = "10.40.4.0/24"
subnet_pep_cidr      = "10.40.5.0/24"
weaviate_private_ip  = "10.40.4.10"     # static; MCP connects here

# --- Weaviate VM + volume ---  💰 VM runs 24/7; disk billed by size
weaviate_vm_size = "Standard_D2s_v5"    # dev: "Standard_B2s". 💰 D2s_v5 ~$70-100/mo, B2s ~$30/mo
weaviate_disk_gb = 128                  # 💰 Premium SSD P10 128GB ~$20/mo (by provisioned size)
weaviate_image   = "cr.weaviate.io/semitechnologies/weaviate:1.27.0"

# --- MCP compute ---  💰 consumption; scale-to-zero possible in dev
mcp_min_replicas = 1                    # set 0 in dev to cut idle cost
mcp_max_replicas = 10
mcp_image_tag    = "v1"

# --- API Management ---  💰 BIGGEST fixed cost
apim_sku            = "Developer_1"     # 💰 ~$50/mo, NO SLA. Prod: "Premium_1" ~$2,800+/mo
apim_publisher_name  = "MCP-Weaviate"
apim_publisher_email = "you@example.com"   # << CHANGE

# --- Per-endpoint rate limits (calls per 60s) ---
rate_limit_retrieve = 100               # authenticated, per user
rate_limit_ingest   = 20                # authenticated + Ingest.Write, per user
rate_limit_public   = 10                # UNAUTHENTICATED, per IP (stricter)

# --- Network posture toggle ---
# false (default) = dev/test: APIM Developer + MCP externally reachable so a single
#                   `terraform apply` works out of the box. Weaviate stays PRIVATE.
# true            = prod: internal-only MCP; REQUIRES apim_sku Premium_1 (VNet injection).
private_networking = false

# --- Optional extras ---  💰
enable_front_door        = false        # 💰 Standard ~$35/mo + usage
enable_kv_private_endpoint = false      # 💰 ~$8/mo (PE + DNS zone)
log_retention_days       = 30           # 💰 controls Log Analytics ingestion cost

# --- Cost guardrail (budget + email alerts) ---  💰 free
budget_amount         = 300             # your monthly ceiling in billing currency
budget_start_date     = "2026-07-01T00:00:00Z"   # first of a month, RFC3339
budget_contact_emails = ["you@example.com"]      # << CHANGE
```

### `local/.env.example`  → copy to `local/.env` (**single place for local**)
```dotenv
# Local-only config. Copy to local/.env before `make local-up`.
WEAVIATE_API_KEY=localdevkey
```

---

## 3. Local App — MCP Service (FastAPI)

### `mcp/requirements.txt`
```text
fastapi==0.115.*
uvicorn[standard]==0.32.*
weaviate-client>=4.9,<5
pydantic>=2,<3
requests==2.32.*
```

### `mcp/Dockerfile`
```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ ./
EXPOSE 8090
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8090"]
```

### `mcp/app/weaviate_client.py`
```python
import os, time, weaviate
from weaviate.classes.init import Auth
from weaviate.classes.config import Configure, Property, DataType

COLLECTION = "DocumentChunk"

def get_client():
    return weaviate.connect_to_custom(
        http_host=os.environ["WEAVIATE_HOST"],
        http_port=int(os.getenv("WEAVIATE_HTTP_PORT", "8080")), http_secure=False,
        grpc_host=os.environ["WEAVIATE_HOST"],
        grpc_port=int(os.getenv("WEAVIATE_GRPC_PORT", "50051")), grpc_secure=False,
        auth_credentials=Auth.api_key(os.environ["WEAVIATE_API_KEY"]),
    )

def connect_with_retry(attempts=30, delay=2):
    last = None
    for _ in range(attempts):
        try:
            c = get_client()
            if c.is_ready():
                return c
        except Exception as e:
            last = e
        time.sleep(delay)
    raise RuntimeError(f"Weaviate not reachable: {last}")

def ensure_schema(client):
    if client.collections.exists(COLLECTION):
        return
    client.collections.create(
        name=COLLECTION,
        vectorizer_config=Configure.Vectorizer.none(),   # client-supplied vectors
        properties=[
            Property(name="content", data_type=DataType.TEXT),
            Property(name="department", data_type=DataType.TEXT),
            Property(name="securityGroups", data_type=DataType.TEXT_ARRAY),
            Property(name="projects", data_type=DataType.TEXT_ARRAY),
            Property(name="sensitivityLabel", data_type=DataType.TEXT),
            Property(name="isPublic", data_type=DataType.BOOL),
        ],
    )
```

### `mcp/app/main.py`
```python
import os
from typing import Optional
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
from weaviate.classes.query import Filter
from weaviate_client import connect_with_retry, ensure_schema, COLLECTION

app = FastAPI(title="MCP Weaviate Retrieval Service")
_client = None

@app.on_event("startup")
def _startup():
    global _client
    _client = connect_with_retry()
    ensure_schema(_client)

@app.on_event("shutdown")
def _shutdown():
    if _client:
        _client.close()

class RetrieveReq(BaseModel):
    vector: list[float]
    k: int = 5

class IngestItem(BaseModel):
    content: str
    vector: list[float]
    department: str = ""
    securityGroups: list[str] = []
    projects: list[str] = []
    sensitivityLabel: str = "internal"
    isPublic: bool = False

class IngestReq(BaseModel):
    items: list[IngestItem]

@app.get("/health")
def health():
    return {"status": "ok", "weaviate_ready": bool(_client and _client.is_ready())}

@app.post("/retrieve")
def retrieve(req: RetrieveReq, x_auth_groups: Optional[str] = Header(default="")):
    # In cloud, APIM validates the JWT and injects X-Auth-Groups. Locally you set it yourself.
    groups = [g.strip() for g in (x_auth_groups or "").split(",") if g.strip()]
    if not groups:
        return {"chunks": []}  # FAIL CLOSED: no authorization context => nothing
    coll = _client.collections.get(COLLECTION)
    res = coll.query.near_vector(
        near_vector=req.vector, limit=req.k,
        filters=Filter.by_property("securityGroups").contains_any(groups),
        return_properties=["content", "department", "projects", "sensitivityLabel"],
    )
    return {"chunks": [o.properties for o in res.objects]}

@app.post("/public")
def public(req: RetrieveReq):
    # UNAUTHENTICATED. Force isPublic == true. Ignore all client input except the query.
    coll = _client.collections.get(COLLECTION)
    res = coll.query.near_vector(
        near_vector=req.vector, limit=req.k,
        filters=Filter.by_property("isPublic").equal(True),   # hard-coded, fail closed
        return_properties=["content", "department"],
    )
    return {"chunks": [o.properties for o in res.objects]}

@app.post("/ingest")
def ingest(req: IngestReq, x_ingest_role: Optional[str] = Header(default="")):
    # In cloud, APIM enforces the Ingest.Write role BEFORE reaching here.
    # Locally, optionally simulate the gate with ENFORCE_LOCAL_INGEST_ROLE=true.
    if os.getenv("ENFORCE_LOCAL_INGEST_ROLE", "false").lower() == "true" \
       and "Ingest.Write" not in (x_ingest_role or ""):
        raise HTTPException(status_code=403, detail="Ingest.Write role required")
    coll = _client.collections.get(COLLECTION)
    with coll.batch.dynamic() as batch:
        for it in req.items:
            batch.add_object(
                properties={
                    "content": it.content, "department": it.department,
                    "securityGroups": it.securityGroups, "projects": it.projects,
                    "sensitivityLabel": it.sensitivityLabel,
                    "isPublic": bool(it.isPublic),   # default NOT public
                },
                vector=it.vector,
            )
    return {"ingested": len(req.items)}
```

### `mcp/app/seed.py`
```python
# Inserts sample docs via the running MCP service. Uses toy 8-dim vectors so the
# local stack works without an embedding model. Replace with real embeddings in prod.
import os, requests

MCP = os.getenv("MCP_URL", "http://localhost:8090")
items = [
    {"content": "Public product overview and pricing.", "vector": [0.10]*8,
     "isPublic": True, "department": "Marketing", "sensitivityLabel": "public"},
    {"content": "Finance Q3 internal report.", "vector": [0.20]*8,
     "securityGroups": ["Finance"], "department": "Finance"},
    {"content": "Legal contract review notes.", "vector": [0.30]*8,
     "securityGroups": ["Legal"], "department": "Legal"},
]
r = requests.post(f"{MCP}/ingest", json={"items": items}, timeout=60)
r.raise_for_status()
print("seed:", r.status_code, r.json())
```

### `local/docker-compose.yml`
```yaml
services:
  weaviate:
    image: cr.weaviate.io/semitechnologies/weaviate:1.27.0
    restart: unless-stopped
    ports: ["8080:8080", "50051:50051"]
    volumes: ["weaviate_data:/var/lib/weaviate"]
    environment:
      PERSISTENCE_DATA_PATH: /var/lib/weaviate
      DEFAULT_VECTORIZER_MODULE: none
      AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED: "false"
      AUTHENTICATION_APIKEY_ENABLED: "true"
      AUTHENTICATION_APIKEY_ALLOWED_KEYS: ${WEAVIATE_API_KEY}
      AUTHENTICATION_APIKEY_USERS: mcp@internal
      AUTHORIZATION_ADMINLIST_ENABLED: "true"
      AUTHORIZATION_ADMINLIST_USERS: mcp@internal
      CLUSTER_HOSTNAME: node1

  mcp:
    build: ../mcp
    restart: unless-stopped
    ports: ["8090:8090"]
    depends_on: [weaviate]
    environment:
      WEAVIATE_HOST: weaviate
      WEAVIATE_HTTP_PORT: "8080"
      WEAVIATE_GRPC_PORT: "50051"
      WEAVIATE_API_KEY: ${WEAVIATE_API_KEY}
      ENFORCE_LOCAL_INGEST_ROLE: "false"

volumes:
  weaviate_data:
```
> `docker compose` auto-loads `local/.env`, so `${WEAVIATE_API_KEY}` resolves there.

---

## 4. Terraform — Providers & Variables

### `terraform/providers.tf`
```hcl
terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.0" }
    azuread = { source = "hashicorp/azuread", version = "~> 3.0" }
    random  = { source = "hashicorp/random",  version = "~> 3.6" }
    tls     = { source = "hashicorp/tls",     version = "~> 4.0" }
    time    = { source = "hashicorp/time",    version = "~> 0.12" }
  }
}
provider "azurerm" { features {} }
provider "azuread" {}
```

### `terraform/variables.tf`
```hcl
variable "prefix" { type = string }
variable "location" { type = string }
variable "tags" { type = map(string), default = {} }

variable "vnet_cidr" { type = string }
variable "subnet_aca_cidr" { type = string }
variable "subnet_weaviate_cidr" { type = string }
variable "subnet_pep_cidr" { type = string }
variable "weaviate_private_ip" { type = string }

variable "weaviate_vm_size" { type = string }
variable "weaviate_disk_gb" { type = number }
variable "weaviate_image" { type = string }

variable "mcp_min_replicas" { type = number }
variable "mcp_max_replicas" { type = number }
variable "mcp_image_tag" { type = string }

variable "apim_sku" { type = string }
variable "apim_publisher_name" { type = string }
variable "apim_publisher_email" { type = string }

variable "rate_limit_retrieve" { type = number }
variable "rate_limit_ingest" { type = number }
variable "rate_limit_public" { type = number }

variable "private_networking" { type = bool, default = false }
variable "enable_front_door" { type = bool, default = false }
variable "enable_kv_private_endpoint" { type = bool, default = false }
variable "log_retention_days" { type = number, default = 30 }

variable "budget_amount" { type = number }
variable "budget_start_date" { type = string }
variable "budget_contact_emails" { type = list(string) }
```

---

## 5. Terraform — Core, Network, Identity

### `terraform/main.tf`
```hcl
data "azurerm_client_config" "current" {}

resource "azurerm_resource_group" "rg" {
  name     = "${var.prefix}-rg"
  location = var.location
  tags     = var.tags
}

locals {
  suffix = substr(md5(azurerm_resource_group.rg.id), 0, 6)
}
```

### `terraform/monitoring.tf`
```hcl
resource "azurerm_log_analytics_workspace" "law" {
  name                = "${var.prefix}-law"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  sku                 = "PerGB2018"
  retention_in_days   = var.log_retention_days
  tags                = var.tags
}

resource "azurerm_application_insights" "appi" {
  name                = "${var.prefix}-appi"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  workspace_id        = azurerm_log_analytics_workspace.law.id
  application_type    = "web"
  tags                = var.tags
}
```

### `terraform/network.tf`
```hcl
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
}

resource "azurerm_subnet" "weaviate" {
  name                 = "snet-weaviate"
  resource_group_name  = azurerm_resource_group.rg.name
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [var.subnet_weaviate_cidr]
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
```

### `terraform/identity.tf`
```hcl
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
```
> **Manual step (note in README):** after apply, assign the `Ingest.Write` app role to the users/service principals allowed to ingest (Entra portal → Enterprise applications → `${prefix}-api` → Users and groups, or via Graph). Terraform creates the role; it does not decide who gets it.

---

## 6. Terraform — Key Vault, ACR, Weaviate VM

### `terraform/keyvault.tf`
```hcl
resource "random_password" "weaviate" {
  length  = 40
  special = false
}

resource "azurerm_key_vault" "kv" {
  name                      = "${var.prefix}kv${local.suffix}"   # <=24 chars
  location                  = azurerm_resource_group.rg.location
  resource_group_name       = azurerm_resource_group.rg.name
  tenant_id                 = data.azurerm_client_config.current.tenant_id
  sku_name                  = "standard"
  enable_rbac_authorization = true
  tags                      = var.tags
}

resource "azurerm_role_assignment" "deployer_kv" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_role_assignment" "mcp_kv" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.mcp.principal_id
}

resource "time_sleep" "kv_rbac" {
  depends_on      = [azurerm_role_assignment.deployer_kv]
  create_duration = "60s"   # let RBAC propagate before writing the secret
}

resource "azurerm_key_vault_secret" "weaviate_key" {
  name         = "weaviate-api-key"
  value        = random_password.weaviate.result
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [time_sleep.kv_rbac]
}
```

### `terraform/acr.tf`
```hcl
resource "azurerm_container_registry" "acr" {
  name                = "${var.prefix}acr${local.suffix}"
  resource_group_name = azurerm_resource_group.rg.name
  location            = azurerm_resource_group.rg.location
  sku                 = "Basic"
  admin_enabled       = false
  tags                = var.tags
}

resource "azurerm_role_assignment" "mcp_acrpull" {
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.mcp.principal_id
}

# Build & push the MCP image into ACR during apply (uses the logged-in az CLI).
resource "terraform_data" "build_push" {
  triggers_replace = [var.mcp_image_tag, filemd5("${path.module}/../mcp/Dockerfile")]
  provisioner "local-exec" {
    command = "az acr build --registry ${azurerm_container_registry.acr.name} --image mcp-service:${var.mcp_image_tag} ${path.module}/../mcp"
  }
  depends_on = [azurerm_container_registry.acr]
}
```

### `terraform/weaviate.tf`
```hcl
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
```

### `terraform/templates/weaviate-cloudinit.yaml.tftpl`
```yaml
#cloud-config
package_update: true
packages:
  - docker.io
runcmd:
  - |
    set -e
    DISK=/dev/disk/azure/scsi1/lun0
    for i in $(seq 1 30); do [ -e "$DISK" ] && break; sleep 5; done
    if ! blkid "$DISK"; then mkfs.ext4 -F "$DISK"; fi
    mkdir -p /mnt/weaviate
    mount "$DISK" /mnt/weaviate
    echo "$DISK /mnt/weaviate ext4 defaults,nofail 0 2" >> /etc/fstab
    systemctl enable --now docker
    docker run -d --restart always --name weaviate \
      -p 8080:8080 -p 50051:50051 \
      -v /mnt/weaviate:/var/lib/weaviate \
      -e PERSISTENCE_DATA_PATH=/var/lib/weaviate \
      -e DEFAULT_VECTORIZER_MODULE=none \
      -e AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED=false \
      -e AUTHENTICATION_APIKEY_ENABLED=true \
      -e AUTHENTICATION_APIKEY_ALLOWED_KEYS=${weaviate_key} \
      -e AUTHENTICATION_APIKEY_USERS=mcp@internal \
      -e AUTHORIZATION_ADMINLIST_ENABLED=true \
      -e AUTHORIZATION_ADMINLIST_USERS=mcp@internal \
      -e CLUSTER_HOSTNAME=node1 \
      ${weaviate_image}
```

---

## 7. Terraform — MCP Container App & APIM

### `terraform/mcp.tf`
```hcl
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
      env { name = "WEAVIATE_HOST"      value = var.weaviate_private_ip }
      env { name = "WEAVIATE_HTTP_PORT" value = "8080" }
      env { name = "WEAVIATE_GRPC_PORT" value = "50051" }
      env { name = "WEAVIATE_API_KEY"   secret_name = "weaviate-key" }
      env { name = "APPLICATIONINSIGHTS_CONNECTION_STRING" value = azurerm_application_insights.appi.connection_string }
    }
  }

  depends_on = [
    terraform_data.build_push,
    azurerm_role_assignment.mcp_acrpull,
    azurerm_role_assignment.mcp_kv,
  ]
}
```

### `terraform/apim.tf`
```hcl
resource "azurerm_api_management" "apim" {
  name                = "${var.prefix}-apim-${local.suffix}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  publisher_name      = var.apim_publisher_name
  publisher_email     = var.apim_publisher_email
  sku_name            = var.apim_sku    # Developer_1 (dev) or Premium_1 (prod, VNet)
  tags                = var.tags
}

resource "azurerm_api_management_api" "mcp" {
  name                  = "mcp-api"
  resource_group_name   = azurerm_resource_group.rg.name
  api_management_name   = azurerm_api_management.apim.name
  revision              = "1"
  display_name          = "MCP Weaviate API"
  path                  = ""
  protocols             = ["https"]
  subscription_required = false
  service_url           = "https://${azurerm_container_app.mcp.ingress[0].fqdn}"
}

locals {
  ops = {
    retrieve = { method = "POST", url = "/retrieve" }
    ingest   = { method = "POST", url = "/ingest" }
    public   = { method = "POST", url = "/public" }
  }
}

resource "azurerm_api_management_api_operation" "op" {
  for_each            = local.ops
  operation_id        = each.key
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name  = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  display_name        = each.key
  method              = each.value.method
  url_template        = each.value.url
}

resource "azurerm_api_management_api_operation_policy" "retrieve" {
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.op["retrieve"].operation_id
  xml_content = templatefile("${path.module}/templates/pol-retrieve.xml.tftpl", {
    tenant_id  = data.azurerm_client_config.current.tenant_id
    api_app_id = azuread_application.api.client_id
    calls      = var.rate_limit_retrieve
  })
}

resource "azurerm_api_management_api_operation_policy" "ingest" {
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.op["ingest"].operation_id
  xml_content = templatefile("${path.module}/templates/pol-ingest.xml.tftpl", {
    tenant_id  = data.azurerm_client_config.current.tenant_id
    api_app_id = azuread_application.api.client_id
    calls      = var.rate_limit_ingest
  })
}

resource "azurerm_api_management_api_operation_policy" "public" {
  api_name            = azurerm_api_management_api.mcp.name
  api_management_name = azurerm_api_management.apim.name
  resource_group_name = azurerm_resource_group.rg.name
  operation_id        = azurerm_api_management_api_operation.op["public"].operation_id
  xml_content = templatefile("${path.module}/templates/pol-public.xml.tftpl", {
    calls = var.rate_limit_public
  })
}
```

### `terraform/templates/pol-retrieve.xml.tftpl`
```xml
<policies>
  <inbound>
    <base />
    <rate-limit-by-key calls="${calls}" renewal-period="60"
        counter-key="@(context.Request.IpAddress)" />
    <validate-jwt header-name="Authorization" failed-validation-httpcode="401"
        output-token-variable-name="jwt">
      <openid-config url="https://login.microsoftonline.com/${tenant_id}/v2.0/.well-known/openid-configuration" />
      <audiences><audience>api://${api_app_id}</audience></audiences>
      <issuers><issuer>https://sts.windows.net/${tenant_id}/</issuer></issuers>
    </validate-jwt>
    <set-header name="X-Auth-Groups" exists-action="override">
      <value>@{ var jwt=(Jwt)context.Variables["jwt"];
        return jwt.Claims.ContainsKey("groups") ? string.Join(",", jwt.Claims["groups"]) : ""; }</value>
    </set-header>
    <set-header name="Authorization" exists-action="delete" />
  </inbound>
  <backend><base /></backend>
  <outbound><base /></outbound>
</policies>
```

### `terraform/templates/pol-ingest.xml.tftpl`
```xml
<policies>
  <inbound>
    <base />
    <rate-limit-by-key calls="${calls}" renewal-period="60"
        counter-key="@(context.Request.IpAddress)" />
    <validate-jwt header-name="Authorization" failed-validation-httpcode="401"
        output-token-variable-name="jwt">
      <openid-config url="https://login.microsoftonline.com/${tenant_id}/v2.0/.well-known/openid-configuration" />
      <audiences><audience>api://${api_app_id}</audience></audiences>
      <issuers><issuer>https://sts.windows.net/${tenant_id}/</issuer></issuers>
    </validate-jwt>
    <choose>
      <when condition="@{ var jwt=(Jwt)context.Variables["jwt"];
          return !(jwt.Claims.ContainsKey("roles") && jwt.Claims["roles"].Contains("Ingest.Write")); }">
        <return-response><set-status code="403" reason="Forbidden" /></return-response>
      </when>
    </choose>
    <set-header name="Authorization" exists-action="delete" />
  </inbound>
  <backend><base /></backend>
  <outbound><base /></outbound>
</policies>
```

### `terraform/templates/pol-public.xml.tftpl`
```xml
<policies>
  <inbound>
    <base />
    <!-- UNAUTHENTICATED. Stricter per-IP limit. Strip anything a client might spoof. -->
    <rate-limit-by-key calls="${calls}" renewal-period="60" counter-key="@(context.Request.IpAddress)" />
    <quota-by-key calls="500" renewal-period="86400" counter-key="@(context.Request.IpAddress)" />
    <set-header name="Authorization" exists-action="delete" />
    <set-header name="X-Auth-Groups" exists-action="delete" />
  </inbound>
  <backend><base /></backend>
  <outbound><base /></outbound>
</policies>
```

---

## 8. Terraform — Front Door (optional), Budget, Outputs

### `terraform/frontdoor.tf`
```hcl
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
```

### `terraform/budget.tf`
```hcl
resource "azurerm_consumption_budget_resource_group" "budget" {
  name              = "${var.prefix}-budget"
  resource_group_id = azurerm_resource_group.rg.id
  amount            = var.budget_amount
  time_grain        = "Monthly"

  time_period { start_date = var.budget_start_date }

  notification {
    enabled        = true
    threshold      = 80
    operator       = "GreaterThanOrEqualTo"
    contact_emails = var.budget_contact_emails
  }
  notification {
    enabled        = true
    threshold      = 100
    operator       = "GreaterThanOrEqualTo"
    contact_emails = var.budget_contact_emails
  }
}
```

### `terraform/outputs.tf`
```hcl
output "resource_group"      { value = azurerm_resource_group.rg.name }
output "apim_gateway_url"    { value = azurerm_api_management.apim.gateway_url }
output "mcp_fqdn"            { value = azurerm_container_app.mcp.ingress[0].fqdn }
output "weaviate_private_ip" { value = var.weaviate_private_ip }
output "key_vault_name"      { value = azurerm_key_vault.kv.name }
output "api_app_id"          { value = azuread_application.api.client_id }
output "weaviate_api_key"    { value = random_password.weaviate.result, sensitive = true }
output "vm_ssh_private_key"  { value = tls_private_key.vm.private_key_pem, sensitive = true }
```

---

## 9. Makefile (single commands) + Verify

### `Makefile`
```makefile
SHELL := /bin/bash
.PHONY: help local-up local-down local-logs seed verify init plan deploy destroy fmt

help:
	@echo "LOCAL (Claude Code may run these):"
	@echo "  make local-up     Build & run Weaviate + MCP locally, seed data"
	@echo "  make local-down   Stop local stack + delete volume"
	@echo "  make verify       Smoke test the local endpoints"
	@echo "AZURE (human runs these manually — DO NOT auto-run):"
	@echo "  make init | plan  Terraform init / plan"
	@echo "  make deploy       terraform apply  (ONE command to bring everything up)"
	@echo "  make destroy      terraform destroy (ONE command to tear everything down)"

# ---------- LOCAL ----------
local-up:
	cd local && docker compose up -d --build
	@echo "waiting for MCP to become healthy..."
	@for i in $$(seq 1 30); do curl -sf http://localhost:8090/health >/dev/null && break; sleep 2; done
	$(MAKE) seed
	@echo "Local stack is up on http://localhost:8090"

local-down:
	cd local && docker compose down -v

local-logs:
	cd local && docker compose logs -f

seed:
	cd local && docker compose exec -T mcp python seed.py

verify:
	@echo "health:" && curl -sf http://localhost:8090/health && echo
	@echo "public (should return the public doc):" && \
	  curl -sf -XPOST http://localhost:8090/public -H 'content-type: application/json' \
	  -d '{"vector":[0.1,0.1,0.1,0.1,0.1,0.1,0.1,0.1],"k":3}' && echo
	@echo "retrieve as Finance (should return the finance doc):" && \
	  curl -sf -XPOST http://localhost:8090/retrieve -H 'content-type: application/json' \
	  -H 'X-Auth-Groups: Finance' \
	  -d '{"vector":[0.2,0.2,0.2,0.2,0.2,0.2,0.2,0.2],"k":3}' && echo
	@echo "retrieve with no groups (should return empty — fail closed):" && \
	  curl -sf -XPOST http://localhost:8090/retrieve -H 'content-type: application/json' \
	  -d '{"vector":[0.2,0.2,0.2,0.2,0.2,0.2,0.2,0.2],"k":3}' && echo

# ---------- AZURE (manual) ----------
init:
	cd terraform && terraform init
plan:
	cd terraform && terraform init && terraform plan
deploy:
	cd terraform && terraform init && terraform apply -auto-approve
destroy:
	cd terraform && terraform destroy -auto-approve
fmt:
	cd terraform && terraform fmt -recursive
```

### §9 Verify (what “working” means locally)
After `make local-up`, `make verify` must show: `/health` ok; `/public` returns the public doc; `/retrieve` with `X-Auth-Groups: Finance` returns the finance doc; `/retrieve` with **no** groups returns **empty** (fail-closed). Claude Code: ensure all four pass.

---

## 10. README.md (Claude Code: generate this)

Include: prerequisites; “edit `terraform/terraform.tfvars` and `local/.env` — the only config files”; local quickstart (`cp local/.env.example local/.env` → `make local-up` → `make verify` → `make local-down`); Azure deploy (`az login`, review `terraform.tfvars`, `make plan`, then `make deploy`; APIM takes 30–45 min); teardown (`make destroy`); the two manual post-deploy notes (assign `Ingest.Write` role; retrieve `weaviate_api_key`/`vm_ssh_private_key` via `terraform output -raw`); and the dev-vs-prod note on `private_networking`.

---

## 11. Cost Notes (indicative — verify in INR)

Inline `💰` comments in `terraform.tfvars` mark the cost drivers. Summary:

| Layer | Dev/test default | Prod (`private_networking=true`) |
|---|---|---|
| API Management | Developer ~$50/mo | Premium ~$2,800+/mo |
| Weaviate VM + disk | B2s + P6 ~$40/mo | D2s/D4s_v5 + P10 ~$90–160/mo |
| MCP (Container Apps) | ~$0–20/mo | ~$30–120/mo |
| Front Door (optional) | off | Standard ~$35/mo |
| Key Vault PE (optional) | off | ~$8/mo |
| Log Analytics / KV / ACR | ~$5–25/mo | ~$25–100/mo |
| **Rough total** | **~$100–150/mo** | **~$3,000–3,300/mo** (APIM Premium dominates) |

**Guardrail:** the `azurerm_consumption_budget_resource_group` in `budget.tf` emails `budget_contact_emails` at 80% and 100% of `budget_amount`. Set both in `terraform.tfvars` before deploying.

> **Prod hardening (when `private_networking=true`):** set `apim_sku="Premium_1"` (VNet injection so APIM can reach the internal MCP), enable the Key Vault private endpoint, and consider Front Door Premium (managed WAF) in front of the public endpoint. Weaviate is private in both profiles.
