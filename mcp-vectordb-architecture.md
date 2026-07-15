# Secure MCP + Weaviate Vector DB Architecture on Azure

## Executive Summary

An **MCP service wraps a self-hosted Weaviate vector database** (running in Docker with a mounted persistent volume) and serves access-controlled document chunks. The system exposes **three endpoints** through API Management:

| Endpoint | Auth | Purpose | Rate limit |
|---|---|---|---|
| `/retrieve` | **Authenticated** (Entra JWT) | RBAC-filtered chunk retrieval | Standard (per user) |
| `/ingest` | **Authenticated + `Ingest.Write` role** | Add documents/vectors/metadata to Weaviate | Moderate (per user) |
| `/public` | **Unauthenticated** | Public-only chunk retrieval for anonymous callers | **Stricter (per IP)** |

Security stays layered: **authentication** at the edge (Entra ID + APIM), **authorization context** extracted from the token by APIM, and **MCP as a pure Weaviate wrapper** that translates that context into a Weaviate `where` filter. Access control is enforced by the filter inside Weaviate — unauthorized chunks are never returned.

### What changed from the previous design
| Change | Detail |
|---|---|
| **Vector DB** | Azure AI Search → **self-hosted Weaviate in Docker** with a **mounted persistent volume** (managed disk). |
| **Metadata filtering** | OData `$filter` → **Weaviate `where` filters** (`ContainsAny`, `Equal`, etc.) on object properties. |
| **New: `/ingest`** | Authenticated, role-gated write path to load chunks + vectors + access metadata into Weaviate. |
| **New: `/public`** | Unauthenticated read path that returns **only `isPublic = true`** chunks, on a **separate, stricter rate limit**. |

---

## 1. Azure Service Mapping

| Component | Azure Service | Why | Alternatives |
|---|---|---|---|
| **API Gateway** | Azure API Management (APIM) | One front door hosting all **three endpoints**, each with its own policy (auth, role check, per-endpoint rate limit, claim extraction) | Azure Front Door (global edge in front of APIM) |
| **Rate Limiting** | APIM `rate-limit-by-key` per operation | Different limits per endpoint — `/public` keyed by **client IP** (stricter), `/retrieve` & `/ingest` keyed by **user/subscription** | Front Door WAF rate-limit rules (extra layer for `/public`) |
| **Authentication** | Microsoft Entra ID (OAuth2/OIDC/SSO) | APIM `validate-jwt` on `/retrieve` and `/ingest`; `/public` skips it entirely | Entra External ID (B2B/B2C) |
| **RBAC / Authorization** | Entra ID groups + **`Ingest.Write` app role**, forwarded by APIM | Retrieval filters by the user's groups; ingest requires the `Ingest.Write` role claim | OPA sidecar for complex policy-as-code |
| **MCP Service** | Azure Container Apps | Hosts the three handlers (retrieve/ingest/public); serverless, KEDA autoscaling; talks to Weaviate over the private network | AKS; App Service |
| **Vector Database** | **Weaviate (Docker)** on a **VM/VMSS + Premium SSD managed disk** | Self-hosted vector DB with a **mounted volume**; block storage gives the IOPS/consistency a DB needs | **AKS StatefulSet + Azure Disk**; Container Apps + Azure Files (NFS) *(caveats below)* |
| **Persistent Volume** | **Azure Premium SSD Managed Disk** mounted at Weaviate's data path | Block storage, encrypted at rest, snapshot-able for backup | Azure Files Premium (NFS) if using Container Apps |
| **Metadata Filtering** | **Weaviate `where` filter** on object properties | Enforced inside Weaviate at query time — non-matching objects never returned | — |
| **Embedding Storage** | Weaviate object vectors + properties (co-located) | Vector + access metadata per object, filtered in one query | — |
| **Query/Ingest Embeddings** | Client-supplied vectors **or** Weaviate `text2vec-transformers` module (self-hosted) | Keeps the design self-hosted; no external LLM required | `text2vec-openai` module if you prefer a hosted embedder |
| **Logging / Monitoring** | Azure Monitor Log Analytics + Application Insights | Central logs/traces across APIM, MCP, Weaviate VM | Event Hubs → Sentinel (SIEM) |
| **Secrets Management** | Azure Key Vault | Weaviate API key, storage keys, certs; consumed via Managed Identity / Container Apps Key Vault references | HashiCorp Vault (multi-cloud only) |
| **Networking** | VNet + Private Endpoints + NSGs | Weaviate VM has **no public IP**; MCP reaches it over private IP; storage/KV via Private Endpoints | Azure Virtual WAN (large hub-spoke) |
| **Container Hosting** | Azure Container Apps (MCP) | Serverless, scale-to-zero in non-prod | AKS |
| **CI/CD** | Azure DevOps Pipelines | Azure RBAC, approvals, Bicep/Terraform | GitHub Actions + OIDC |
| **Identity (svc-to-svc)** | Managed Identities | MCP → Key Vault without static creds; VM → Key Vault to fetch Weaviate key | Workload Identity Federation (AKS) |

> **Why not Container Apps for Weaviate by default?** Weaviate is stateful and (with the v4 client) uses **two ports** (HTTP 8080 + gRPC 50051); Container Apps ingress is single-port, and Azure **Files (SMB)** can struggle with a DB's memory-mapped/locking I/O. A **VM/VMSS + managed disk** (or **AKS StatefulSet + Azure Disk**) is the robust choice. Container Apps + Azure Files (NFS) is viable for light/dev use.

---

## 2. End-to-End Request Flows

### Flow A — Authenticated Retrieval (`/retrieve`)
1. Client → **Front Door/WAF** → **APIM `/retrieve`** with a bearer token.
2. APIM applies the **standard per-user rate limit**, runs `validate-jwt`, extracts the `groups` claim into `X-Auth-Groups`, and **deletes the inbound `Authorization` header**.
3. APIM → **MCP**.
4. MCP builds a Weaviate `where` filter: `securityGroups ContainsAny [user groups]`. **Fail closed** — no groups ⇒ a filter that matches nothing.
5. MCP → **Weaviate** `nearVector` + `where` (data read from the **mounted volume**).
6. Weaviate returns **only authorized chunks**; MCP → APIM → client.

### Flow B — Authenticated Ingest (`/ingest`)
1. Client with an **`Ingest.Write`** role in its token → APIM `/ingest`.
2. APIM applies the **moderate per-user rate limit**, runs `validate-jwt`, and **rejects (403)** if the `roles` claim lacks `Ingest.Write`.
3. APIM → MCP with documents + vectors + access metadata.
4. MCP validates/normalizes metadata (defaults `isPublic=false`, stamps access labels), then **upserts** objects into Weaviate.
5. Weaviate **persists to the mounted volume**; MCP returns the result.

### Flow C — Public Unauthenticated (`/public`)
1. Anonymous client → **Front Door/WAF** → APIM `/public`. **No token.**
2. APIM applies a **stricter per-IP rate limit**, **skips JWT validation**, and **strips any client-supplied auth/groups headers**.
3. APIM → MCP.
4. MCP **forcibly** applies `isPublic == true` and **ignores any client-supplied filter or groups**. Fail closed.
5. MCP → Weaviate `nearVector` + `where isPublic=true` → returns **only public chunks** → APIM → client.

---

## 3. Mermaid Architecture Diagram

```mermaid
flowchart TB
    Client(["🧑‍💻 Authenticated Client"])
    PublicClient(["🌍 Public / Anonymous Client"])

    subgraph Edge["🌐 Edge Layer"]
        direction LR
        AFD["🛡️ Azure Front Door + WAF"]
        APIM["🚪 Azure API Management<br/>3 Endpoints • Per-Endpoint Rate Limits<br/>JWT Validation • Claim Extraction"]
    end

    subgraph Identity["🔐 Identity Layer"]
        Entra["🪪 Microsoft Entra ID<br/>OAuth2 / OIDC / SSO<br/>Issues group / role claims"]
    end

    subgraph MCP["🔧 MCP Layer"]
        MCPServer["📦 MCP Service<br/>Azure Container Apps<br/>Retrieve • Ingest • Public handlers<br/>Builds Weaviate where-filters<br/>No Identity • No RBAC ownership"]
    end

    subgraph VectorDB["🗄️ Vector Database Layer"]
        Weaviate["🧬 Weaviate (Dockerized)<br/>VM / VMSS or AKS<br/>Vectors + Metadata Properties"]
        Volume[("💾 Mounted Volume<br/>Azure Premium SSD Managed Disk")]
    end

    subgraph Ops["📊 Cross-Cutting"]
        KeyVault["🔑 Azure Key Vault"]
        Monitor["📈 Azure Monitor"]
    end

    Client -->|"HTTPS + Bearer Token"| AFD
    PublicClient -->|"HTTPS (No Token)"| AFD
    AFD -->|"Routed Request"| APIM

    APIM -->|"Token Validation Request"| Entra
    Entra -->|"JWT + Group / Role Claims"| APIM

    APIM -->|"① /retrieve — Authenticated<br/>Query + Auth Context Header<br/>Rate Limit: standard, per user"| MCPServer
    APIM -->|"② /ingest — Auth + Ingest.Write role<br/>Docs + Vectors + Metadata<br/>Rate Limit: moderate, per user"| MCPServer
    APIM -->|"③ /public — Unauthenticated<br/>Public-only Query<br/>Rate Limit: STRICTER, per IP"| MCPServer

    MCPServer -->|"nearVector + where Filter"| Weaviate
    MCPServer -->|"Upsert Objects (Ingest)"| Weaviate
    Weaviate -->|"Filtered / Public Chunks"| MCPServer
    Weaviate <-->|"Persist Data"| Volume

    MCPServer -.->|"Secrets Retrieval"| KeyVault
    MCPServer -.->|"Telemetry"| Monitor
    APIM -.->|"Telemetry"| Monitor
    Weaviate -.->|"Telemetry"| Monitor

    classDef edge fill:#1B2A3A,stroke:#5D8AA8,stroke-width:2px,color:#E8EDF2
    classDef id fill:#2A1B38,stroke:#8E6BAE,stroke-width:2px,color:#EDE4F5
    classDef mcp fill:#1A3022,stroke:#5A9E6F,stroke-width:2px,color:#E2F0E6
    classDef search fill:#3A1A1A,stroke:#C25A5A,stroke-width:2px,color:#F5E4E4
    classDef ops fill:#2D2D2D,stroke:#8A8A8A,stroke-width:2px,color:#E8E8E8
    classDef client fill:#152238,stroke:#4A7AB5,stroke-width:2px,color:#DCE8F5
    classDef storage fill:#2E2A1A,stroke:#B5A15D,stroke-width:2px,color:#F5EFDC

    class AFD,APIM edge
    class Entra id
    class MCPServer mcp
    class Weaviate search
    class Volume storage
    class KeyVault,Monitor ops
    class Client,PublicClient client
```

**Guarantees visible in the diagram:**
- MCP has **no edge to Entra ID** — it never validates identity; it only translates the APIM-supplied context.
- The `/public` path is visibly on a **stricter, per-IP** limit and carries **no auth context**.
- Weaviate persists to a **mounted managed disk**; MCP is its only client.

---

## 4. Security Considerations

**Authentication.** Entra ID issues OAuth2/OIDC tokens. APIM's `validate-jwt` verifies tokens on `/retrieve` and `/ingest`. `/public` deliberately skips authentication but is compensated by a stricter rate limit and a hard public-only filter.

**Authorization.** Entra ID decides group/role membership; APIM forwards it. `/retrieve` uses the user's `groups`; `/ingest` requires the `Ingest.Write` **app role** (APIM returns 403 if absent). MCP never invents or stores roles.

**Where RBAC is evaluated.** Authentication + claim/role checks at **APIM**; translation of context → Weaviate `where` filter at **MCP** (a mechanical mapping of token-derived values, not a role decision).

**Metadata filtering.** Every object carries access properties (`securityGroups`, `department`, `projects`, `sensitivityLabel`, `isPublic`). At query time these become a Weaviate `where` filter evaluated **inside Weaviate**, so unauthorized objects are structurally excluded regardless of similarity.

**Public endpoint — the critical control.** On `/public`, MCP **forcibly** sets `isPublic == true` and **ignores any client-supplied filter, groups, or headers**. APIM also strips inbound auth/groups headers on this route. This prevents the unauthenticated path from becoming a data-leak vector. It **fails closed**.

**Ingest endpoint hardening.** Role-gated (`Ingest.Write`); MCP validates/normalizes metadata, defaults `isPublic=false`, and only marks content public deliberately. Consider payload size limits and schema validation to prevent poisoning.

**Weaviate hardening.** Weaviate runs with **anonymous access disabled** and **API-key auth**; the key lives in **Key Vault**. Weaviate has **no public IP** and is reachable only from MCP over the private VNet. The **managed disk is encrypted at rest** (add CMK for stricter compliance).

**Header trust boundary.** MCP trusts `X-Auth-Groups`/`X-Public-Only` **only because it is reachable exclusively via APIM** over the private network (internal ingress + NSGs). Never expose MCP or Weaviate publicly.

---

## 5. Deployment Recommendation

**Weaviate hosting + volume (pick one):**
1. **VM/VMSS + Premium SSD Managed Disk (recommended, literal "Docker + mounted volume").** Docker runs Weaviate with a bind-mount to the disk mounted at `/var/lib/weaviate`. Best block-storage performance; simple.
2. **AKS StatefulSet + Azure Disk PVC.** Orchestrated, self-healing, rolling upgrades; best for scale/HA.
3. **Container Apps + Azure Files (NFS Premium).** Serverless, but single-ingress-port + file-storage caveats — dev/light use.

**Sizing.** Weaviate keeps the vector index largely in RAM (≈ vectors × dimensions × 4 bytes + overhead). Start with **2 vCPU / 8–16 GB RAM** (e.g., `Standard_D2s_v5`/`D4s_v5`) and a **Premium SSD** sized to your corpus (e.g., P6/P10). Scale RAM with object count.

**Networking.** Hub-spoke VNet: APIM (Premium if VNet-injected) in the edge spoke; MCP (Container Apps, internal ingress) in the compute spoke; **Weaviate VM with no public IP** + storage/Key Vault via **Private Endpoints** in the data spoke. NSGs deny-by-default; allow only APIM→MCP and MCP→Weaviate(8080/50051)→Key Vault.

**High availability.** VMSS or **AKS multi-node Weaviate cluster** (replication factor ≥ 2) for query HA; snapshot the managed disk on a schedule and/or use **Weaviate's backup module to Azure Blob** for point-in-time recovery. APIM Premium multi-region + Front Door for global failover.

**Scalability.** MCP scales via KEDA (HTTP concurrency). Weaviate scales vertically (RAM) and horizontally (cluster/sharding). `/public` traffic is isolated by its own rate limit so anonymous load can't starve authenticated users.

**Cost optimization.** Self-hosting Weaviate replaces the fixed AI Search unit fee with **VM + disk** (often cheaper, but you own the ops). Use **burstable B-series** VMs in dev, scale-to-zero MCP in non-prod, APIM Developer/Standard unless VNet injection forces Premium, and set Log Analytics retention + budgets. Snapshot rather than run duplicate DBs for backup.

---

*Identity (Entra ID), authorization handoff (APIM), retrieval/ingest execution (MCP), and vector storage (self-hosted Weaviate on a mounted disk) stay strictly separated. The unauthenticated `/public` path is fail-closed to public-only content and rate-limited independently, so no single component or endpoint can grant unauthorized access.*
