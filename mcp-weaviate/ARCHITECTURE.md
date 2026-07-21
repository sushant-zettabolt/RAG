# Architecture — Azure Resource Topology

Every resource this stack creates, where it lives, what crosses each boundary, and on
which port. Grounded in `terraform/*.tf` and `terraform.tfvars` (`prefix = "mcpwv"`,
`location = "centralindia"`).

`<sfx>` = `substr(md5(rg.id), 0, 6)` (`main.tf:10`) — a stable per-deployment suffix for
globally-unique names (ACR, Key Vault, APIM).

> Diagrams show the **default posture**: `private_networking = false`,
> `enable_front_door = false`, `enable_kv_private_endpoint = false`.
> Per-group changes from `DESIGN-per-group-tools.md` are marked **[PG]**.

---

## 1. Resource topology

```mermaid
flowchart TB
    subgraph NET["🌐 Public Internet"]
        CLI["MCP Client"]
        JINA["api.jina.ai<br/>embeddings"]
        CRW["cr.weaviate.io<br/>image registry"]
    end

    subgraph ENTRA["🔑 Entra ID — tenant scope, NOT in the RG"]
        APP["App registration<br/><b>mcpwv-api</b><br/>api://client_id<br/>group_membership_claims=SecurityGroup<br/>app_role: Ingest.Write"]
        SP["Service Principal"]
        GRP["Security groups<br/><b>mcpwv-UG1 … mcpwv-UG4</b><br/>for_each var.security_groups"]
        JWKS["JWKS / OIDC metadata<br/>login.microsoftonline.com"]
    end

    subgraph RG["📦 Resource Group — mcpwv-rg (centralindia)"]
        direction TB

        AFD["<b>mcpwv-afd</b> — Front Door<br/>Standard_AzureFrontDoor<br/>⚠️ count=0, profile only, no route"]

        APIM["<b>mcpwv-apim-&lt;sfx&gt;</b> — API Management<br/>SKU Developer_1 · ~$50/mo · no SLA<br/>⚠️ NOT VNet-injected — fully public<br/>path='' · subscription_required=false<br/><br/>ops: POST/GET/DELETE /mcp/ · POST /ingest<br/><b>[PG]</b> → /mcp/public/ + /mcp/UG1..UG4/ × 3 verbs"]

        subgraph VNET["🔒 mcpwv-vnet — 10.40.0.0/16"]
            direction TB

            subgraph SNACA["snet-aca — 10.40.2.0/23"]
                CAE["<b>mcpwv-cae</b><br/>Container App Environment<br/>infrastructure_subnet_id=snet-aca<br/>internal_load_balancer_enabled=false"]
                CA["<b>mcpwv-mcp</b> — Container App<br/>image: mcp-service:v1 · 0.5 vCPU / 1Gi<br/>replicas 1–10 · revision_mode=Single<br/>ingress: external, target_port <b>8090</b><br/>ip_security_restriction = APIM public IPs"]
            end

            subgraph SNWV["snet-weaviate — 10.40.4.0/24"]
                NSG["<b>mcpwv-nsg-weaviate</b><br/>100 Allow 10.40.2.0/23 → 8080,50051<br/>4096 Deny * inbound"]
                NIC["mcpwv-weaviate-nic<br/>static <b>10.40.4.10</b>"]
                VM["<b>mcpwv-weaviate-vm</b><br/>Standard_D2s_v5 · Ubuntu 24.04<br/>cloud-init → weaviate:1.27.0<br/>no public IP"]
                OSD["os disk — Premium_LRS"]
                DSK["mcpwv-weaviate-data<br/>Premium_LRS 128GB · lun 0"]
            end

            subgraph SNPEP["snet-pep — 10.40.5.0/24"]
                PEP["⚠️ <b>EMPTY</b><br/>no private endpoint exists<br/>see §5.2"]
            end
        end

        ACR["<b>mcpwvacr&lt;sfx&gt;</b> — Container Registry<br/>Basic · admin_enabled=false<br/>public endpoint"]
        KV["<b>mcpwvkv&lt;sfx&gt;</b> — Key Vault<br/>standard · RBAC auth<br/>public endpoint<br/>secrets: weaviate-api-key, jina-api-key"]
        MI["<b>mcpwv-mcp-mi</b><br/>User-Assigned Managed Identity<br/>AcrPull on ACR · KV Secrets User on KV"]
        LAW["<b>mcpwv-law</b><br/>Log Analytics · PerGB2018 · 30d"]
        APPI["<b>mcpwv-appi</b><br/>App Insights → LAW"]
        BUD["<b>mcpwv-budget</b><br/>$300/mo · alerts at 80% / 100%"]
    end

    CLI -->|"① HTTPS 443<br/>Bearer JWT<br/>mcpwv-apim-&lt;sfx&gt;.azure-api.net"| APIM
    AFD -.->|"disabled"| APIM
    APIM -.->|"② validate-jwt — OFFLINE<br/>cached JWKS, no per-request call"| JWKS
    APP --> SP
    APP -.->|"issues tokens with<br/>groups = object IDs"| JWKS
    GRP -.->|"object IDs → GROUP_MAP env"| CA

    APIM ==>|"③ HTTPS 443 — ⚠️ OVER THE PUBLIC INTERNET<br/>X-Auth-Groups: guid,guid<br/>Authorization stripped<br/>to mcpwv-mcp.&lt;env&gt;.centralindia.azurecontainerapps.io"| CA

    CA -->|"④ HTTP <b>8080</b> + gRPC <b>50051</b><br/>inside VNet, NSG-permitted"| NIC
    NSG -.->|"guards"| NIC
    NIC --> VM
    VM --- OSD
    VM --- DSK
    VM -.->|"cloud-init pull"| CRW

    CA -->|"⑤ HTTPS — embed query<br/>egress to internet"| JINA
    CA -->|"image pull via MI"| ACR
    CA -->|"secret refs resolved via MI"| KV
    MI -.->|"AcrPull"| ACR
    MI -.->|"KV Secrets User"| KV
    CA -.->|"telemetry"| APPI
    CAE -.->|"container logs"| LAW
    APPI --> LAW

    style APIM fill:#1e3a5f,color:#fff
    style CA fill:#1e3a5f,color:#fff
    style VM fill:#4a1e5f,color:#fff
    style PEP fill:#78350f,color:#fff
    style AFD fill:#78350f,color:#fff
    style NSG fill:#14532d,color:#fff
```

---

## 2. The single most important fact in that diagram

**Edge ③ leaves Azure's private space.** APIM has **no VNet configuration at all** — there
is no `virtual_network_type` or `virtual_network_configuration` block anywhere in
`apim.tf`. And `service_url` (`apim.tf:20`) points at the Container App's **public** FQDN.

So the real path is:

```
Internet → APIM (public) → PUBLIC INTERNET → Container App (public ingress) → VNet → Weaviate (private)
```

The VNet protects **exactly one thing: Weaviate.** The Container App is not "inside the
network" in any meaningful sense — it is a public endpoint whose only defence is
`ip_security_restriction` allowing APIM's public IPs (`mcp.tf:53-61`).

That is not a criticism — the comment at `mcp.tf:47-52` shows it was a deliberate choice,
and the allowlist genuinely does make APIM the only way in. But "we have a VNet" and
"traffic stays private" are different claims, and only the first is true here.

---

## 3. Request path — one authenticated `UG1` tool call **[PG]**

```mermaid
sequenceDiagram
    autonumber
    participant C as MCP Client
    participant A as APIM<br/>mcpwv-apim
    participant E as Entra JWKS
    participant K as Container App<br/>mcpwv-mcp:8090
    participant KV as Key Vault
    participant J as api.jina.ai
    participant W as Weaviate<br/>10.40.4.10

    Note over K,KV: at container start
    K->>KV: resolve weaviate-key / jina-key via MI
    KV-->>K: secret values → env

    C->>A: POST /mcp/UG1/ + Bearer JWT<br/>{"method":"tools/call","params":{"name":"UG1"}}
    Note over A,E: JWKS cached — no network call per request
    A->>A: validate-jwt (sig/exp/aud/iss)<br/>fail → 401
    A->>A: groups claim contains UG1 guid?<br/>no → 403
    A->>A: rate-limit-by-key (jwt.Subject)
    A->>A: set X-Auth-Groups = guids<br/>delete Authorization

    A->>K: POST /mcp/UG1/ (public internet, IP-allowlisted)
    K->>K: resolve_groups(X-Auth-Groups)<br/>GROUP_MAP: guid → "UG1"<br/>empty → fail closed
    K->>J: POST /v1/embeddings (query, task=retrieval.query)
    J-->>K: 1024-dim vector
    K->>W: gRPC :50051 near_vector<br/>filter securityGroups contains_any ["UG1"]
    W-->>K: top-k chunks
    K-->>A: 200 JSON-RPC result
    A-->>C: 200
```

Two things this makes obvious:

- **Every search is an outbound internet call to Jina** (step 12). Retrieval latency and
  availability are bound to a third party, and a Jina outage is a full retrieval outage.
- **`401`/`403` are decided entirely in steps 5–6** — inside APIM, before Python is ever
  reached. That is the whole reason the per-group design puts the group in the URL.

---

## 4. Full resource inventory

| Resource | Terraform | Where | What it does | 💰 |
|---|---|---|---|---|
| `mcpwv-rg` | `main.tf:3` | centralindia | Container for everything | — |
| `mcpwv-apim-<sfx>` | `apim.tf:1` | RG, **public** | JWT validation, group→header, rate limit, 401/403 | ~$50/mo |
| `mcpwv-vnet` | `network.tf:1` | RG | 10.40.0.0/16 | free |
| `snet-aca` | `network.tf:9` | VNet | Container Apps infra · /23 minimum | free |
| `snet-weaviate` | `network.tf:16` | VNet | VM subnet | free |
| `snet-pep` | `network.tf:23` | VNet | ⚠️ **unused** — §5.2 | free |
| `mcpwv-nsg-weaviate` | `network.tf:31` | snet-weaviate | Allow aca→8080/50051; deny rest | free |
| `mcpwv-cae` | `mcp.tf:1` | snet-aca | Container Apps env, logs→LAW | free |
| `mcpwv-mcp` | `mcp.tf:11` | snet-aca | FastAPI + MCP mounts, port 8090 | consumption |
| `mcpwv-weaviate-vm` | `weaviate.tf:27` | snet-weaviate | D2s_v5, weaviate:1.27.0 | ~$70-100/mo |
| `mcpwv-weaviate-nic` | `weaviate.tf:6` | snet-weaviate | static 10.40.4.10 | free |
| `mcpwv-weaviate-data` | `weaviate.tf:18` | RG | Premium_LRS 128GB | ~$20/mo |
| `mcpwvacr<sfx>` | `acr.tf:1` | RG, public | Image registry, `az acr build` | ~$5/mo |
| `mcpwvkv<sfx>` | `keyvault.tf:6` | RG, public | weaviate-api-key, jina-api-key | ~free |
| `mcpwv-mcp-mi` | `identity.tf:37` | RG | AcrPull + KV Secrets User | free |
| `mcpwv-law` | `monitoring.tf:1` | RG | Logs, 30d | ingestion |
| `mcpwv-appi` | `monitoring.tf:10` | RG | Telemetry → LAW | ingestion |
| `mcpwv-budget` | `budget.tf:1` | RG | $300 ceiling, 80/100% alerts | free |
| `mcpwv-afd` | `frontdoor.tf:1` | RG | ⚠️ stub, count=0 | ~$35/mo if on |
| `mcpwv-api` | `identity.tf:3` | **Entra** | App reg, `Ingest.Write`, groups claim | free |
| `mcpwv-UG1..UG4` | `identity.tf:31` | **Entra** | Security groups → `groups` claim | free |

---

## 5. Findings

Three things reading the wiring turned up. None break the default deploy.

### 5.1 `private_networking = true` would break the deployment

`terraform.tfvars:48` says this mode *"REQUIRES apim_sku Premium_1 (VNet injection)"* — but
**the Terraform never implements VNet injection.** There is no
`virtual_network_configuration` block in `apim.tf`.

Setting the flag to `true` does two things:
- `mcp.tf:7` — CAE gets an internal load balancer
- `mcp.tf:43` — ingress becomes internal-only

…so the Container App's FQDN resolves only inside the VNet. APIM, still outside it, keeps
`service_url` pointed at that now-unreachable host. **`terraform apply` succeeds and every
request 502s.** Changing the SKU to `Premium_1` doesn't help either — injection is
configuration, not a SKU side-effect.

The flag is a trap as written. Either wire up injection, or make it fail loudly with a
`precondition`.

### 5.2 `snet-pep` and `enable_kv_private_endpoint` are dead

`enable_kv_private_endpoint` is declared (`variables.tf:71`) and set (`terraform.tfvars:53`)
but **referenced by no resource**. There is no `azurerm_private_endpoint` anywhere. The
`snet-pep` subnet is created and stays empty forever.

Harmless (an empty subnet is free) but it reads as though private endpoints are a supported
toggle, and they are not — flipping the flag does exactly nothing.

### 5.3 Weaviate has no backup, and the disk outlives nothing

`Premium_LRS` is *local* redundancy — three copies in one datacentre. There is no snapshot
schedule, no backup vault, no second node. Losing the VM's zone loses the vector store, and
re-ingesting means re-embedding everything through Jina (i.e. paying for it again). Already
noted in `LEARNING-MAP.md:65-67` as out of scope — flagging here because the diagram makes
the single point of failure visually obvious.

---

## 6. What **[PG]** changes

Only two boxes in §1 change shape. **No new Azure resources.**

| Box | Change |
|---|---|
| `mcpwv-apim-<sfx>` | 4 operations → **16** (`(4 UG + 1 public) × 3 verbs + ingest`), each with its own generated policy. All from `for_each`. |
| `mcpwv-mcp` | 1 mount → **5** mounts, one MCPServer + one tool each. Same container, same port, same image. |
| `mcpwv-UG1..UG4` | Already generated from `var.security_groups`. Set it to `["UG1","UG2","UG3","UG4"]`. |

Everything else — VNet, NSG, VM, disks, ACR, KV, MI, LAW, App Insights, budget — is
**untouched**. The per-group redesign is a policy-and-mount change, not an infrastructure
change. That is the cheapest possible shape for it, and it's worth telling the lead.

---

## 7. What the **WorkOS OAuth** path changes (optional, `feat/mcp-oauth-entra-bridge`)

The diagrams above are the **default** (`workos_issuer = ""`): APIM validates an **Entra**
bearer token the user mints by hand. Set `workos_issuer` and the same code switches to a
real MCP Authorization flow so the client logs in via browser SSO **once** and refreshes
silently. See `DESIGN-oauth-workos.md`. **Still no new Azure resources** — it is again a
policy-and-env change, plus one anonymous metadata operation.

| Box | Change when `workos_issuer` is set (`local.oauth_enabled`) |
|---|---|
| `mcpwv-apim-<sfx>` | Each `/mcp/<group>/` op uses **`pol-group-workos`** instead of `pol-group`: `validate-jwt` trusts **WorkOS** (`${issuer}/.well-known/openid-configuration`, `aud = workos_audience`), a no-token request returns **401 + `WWW-Authenticate: Bearer resource_metadata=…`**, and the 403 check compares the groups claim against the group **NAME** (`UG1`), not an Entra GUID. **One new op:** anonymous `GET /.well-known/oauth-protected-resource` (RFC 9728) pointing the client at WorkOS. |
| `mcpwv-mcp` | **`GROUP_MAP` is cleared** (`mcp.tf:107`). WorkOS tokens carry names, so a GUID→name map would drop them → silent `[]`. Names now pass through `resolve_groups` unchanged. |
| Entra | No longer the token issuer the gateway trusts — it is the **SSO + SCIM source** WorkOS federates to. The user still signs in with their corporate account; WorkOS mints the JWT APIM validates. |

Flow: client → 401+`WWW-Authenticate` → `GET /.well-known/oauth-protected-resource` →
WorkOS DCR/authorize → **Entra SSO login (once)** → WorkOS token → APIM `validate-jwt`
(WorkOS) → container. Deploy/verify steps: `DEPLOY-AND-TEST.md` Path B; dashboard setup:
`WORKOS-SETUP.md`. This path is **deploy-verified only** — no local APIM.

---
*Per-group (§1–6) grounded at `feat/per-group-tool-rbac`; the OAuth path (§7) at
`feat/mcp-oauth-entra-bridge`. Diagrams render on GitHub.*
