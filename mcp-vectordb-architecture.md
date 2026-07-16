# Secure MCP + Weaviate Vector DB Architecture on Azure

## Executive Summary

An **MCP service wraps a self-hosted Weaviate vector database** (running in Docker with a mounted persistent volume) and serves access-controlled document chunks. **Reading is MCP-only**: all retrieval arrives over the Model Context Protocol (Streamable HTTP) on a **single `/mcp/` endpoint**, so the RBAC filter has exactly one implementation. Writing and health are REST. Two routes through API Management:

| Route | Kind | Auth | Purpose | Rate limit |
|---|---|---|---|---|
| `/mcp/` | **MCP** | **Optional** (Entra JWT) | Semantic search — `search_documents` (role-based) + `search_public_documents` (public) | per user if authenticated, else stricter per IP |
| `/ingest` | **REST** | **Authenticated + `Ingest.Write` role** | Add documents/vectors/metadata to Weaviate | Moderate (per user) |

The `/mcp/` endpoint makes authentication **optional**: a request carrying a bearer token is validated and its groups injected (role-based results); a request with no token is passed through anonymously with `X-Auth-Groups` stripped (public results). Both tools are visible to every caller. The guarantee rests on the tools themselves — `search_documents` **fails closed to empty** when it sees no groups, and `search_public_documents` can only ever return `isPublic == true` rows. Because the endpoint is shared, an anonymous caller *sees* `search_documents` and may call it; it simply returns nothing.

Security stays layered: **authentication** at the edge (Entra ID + APIM), **authorization context** extracted from the token by APIM, and **MCP as a pure Weaviate wrapper** that translates that context into a Weaviate `where` filter. Access control is enforced by the filter inside Weaviate — unauthorized chunks are never returned.

### What changed from the previous design
| Change | Detail |
|---|---|
| **Vector DB** | Azure AI Search → **self-hosted Weaviate in Docker** with a **mounted persistent volume** (managed disk). |
| **Metadata filtering** | OData `$filter` → **Weaviate `where` filters** (`ContainsAny`, `Equal`, etc.) on object properties. |
| **Retrieval is MCP** | REST `/retrieve` and `/public` are **gone**. Both read paths are MCP tools on one endpoint, so an agent can point at the service directly and the filter has one home. |
| **One endpoint, optional auth** | A single `/mcp/` route serves both authenticated and anonymous callers; APIM decides which by whether a token is present. Simpler than a second server, at the cost of hiding the authorized tool from anonymous `tools/list` — so the fail-closed check is load-bearing. |
| **Server-side embedding** | The MCP tools take **text** and embed it (Jina API), so callers no longer need to reproduce the model client-side. Ingest still carries vectors. |
| **Kept: `/ingest`** | Authenticated, role-gated write path to load chunks + vectors + access metadata into Weaviate. |

---

## 1. Azure Service Mapping

| Component | Azure Service | Why | Alternatives |
|---|---|---|---|
| **API Gateway** | Azure API Management (APIM) | One front door hosting both routes, each with its own policy (auth, role check, per-route rate limit, claim extraction). MCP needs **POST + GET + DELETE** routed (JSON-RPC, SSE stream, session end) and `buffer-response="false"` so the stream isn't held | Azure Front Door (global edge in front of APIM) |
| **Rate Limiting** | APIM `rate-limit-by-key` per operation | On `/mcp/` a `<choose>` splits it: authenticated calls keyed by **token subject** (per user), anonymous calls by **client IP** on a stricter number plus a daily quota — an IP counter alone would throttle a NAT'd office as one caller | Front Door WAF rate-limit rules (extra layer for anonymous traffic) |
| **Authentication** | Microsoft Entra ID (OAuth2/OIDC/SSO) | On `/mcp/` `validate-jwt` runs **only if an `Authorization` header is present** (auth is optional there); on `/ingest` it is always required | Entra External ID (B2B/B2C) |
| **RBAC / Authorization** | Entra ID groups + **`Ingest.Write` app role**, forwarded by APIM | Retrieval filters by the user's groups; ingest requires the `Ingest.Write` role claim. The `groups` claim carries **object IDs**, mapped back to names by `GROUP_MAP` | OPA sidecar for complex policy-as-code |
| **MCP Service** | Azure Container Apps | Hosts both MCP servers + REST ingest; serverless, KEDA autoscaling; talks to Weaviate over the private network. Ingress is **IP-restricted to APIM** so the token check can't be bypassed | AKS; App Service |
| **Vector Database** | **Weaviate (Docker)** on a **VM/VMSS + Premium SSD managed disk** | Self-hosted vector DB with a **mounted volume**; block storage gives the IOPS/consistency a DB needs | **AKS StatefulSet + Azure Disk**; Container Apps + Azure Files (NFS) *(caveats below)* |
| **Persistent Volume** | **Azure Premium SSD Managed Disk** mounted at Weaviate's data path | Block storage, encrypted at rest, snapshot-able for backup | Azure Files Premium (NFS) if using Container Apps |
| **Metadata Filtering** | **Weaviate `where` filter** on object properties | Enforced inside Weaviate at query time — non-matching objects never returned | — |
| **Embedding Storage** | Weaviate object vectors + properties (co-located) | Vector + access metadata per object, filtered in one query | — |
| **Query Embeddings** | **Jina embeddings API**, called by the MCP service at query time | The tools take text, so the service must embed it; task-aware adapters (`retrieval.query` vs `retrieval.passage`) matter for quality. Key in Key Vault | Self-hosted `text2vec-transformers` to avoid an external call |
| **Ingest Embeddings** | Client-supplied vectors | Ingest is a bulk path; callers embed offline. **Must match the query model and width** or retrieval is noise — `/ingest` enforces the width, the model is on the caller | Have the service embed passages too, at the cost of ingest latency |
| **Logging / Monitoring** | Azure Monitor Log Analytics + Application Insights | Central logs/traces across APIM, MCP, Weaviate VM | Event Hubs → Sentinel (SIEM) |
| **Secrets Management** | Azure Key Vault | Weaviate API key, storage keys, certs; consumed via Managed Identity / Container Apps Key Vault references | HashiCorp Vault (multi-cloud only) |
| **Networking** | VNet + Private Endpoints + NSGs | Weaviate VM has **no public IP**; MCP reaches it over private IP; storage/KV via Private Endpoints | Azure Virtual WAN (large hub-spoke) |
| **Container Hosting** | Azure Container Apps (MCP) | Serverless, scale-to-zero in non-prod | AKS |
| **CI/CD** | Azure DevOps Pipelines | Azure RBAC, approvals, Bicep/Terraform | GitHub Actions + OIDC |
| **Identity (svc-to-svc)** | Managed Identities | MCP → Key Vault without static creds; VM → Key Vault to fetch Weaviate key | Workload Identity Federation (AKS) |

> **Why not Container Apps for Weaviate by default?** Weaviate is stateful and (with the v4 client) uses **two ports** (HTTP 8080 + gRPC 50051); Container Apps ingress is single-port, and Azure **Files (SMB)** can struggle with a DB's memory-mapped/locking I/O. A **VM/VMSS + managed disk** (or **AKS StatefulSet + Azure Disk**) is the robust choice. Container Apps + Azure Files (NFS) is viable for light/dev use.

---

## 2. End-to-End Request Flows

Both retrieval flows hit the **same `/mcp/` endpoint**; APIM branches on whether an `Authorization` header is present.

### Flow A — Authenticated Retrieval (MCP `/mcp/`, token present, tool `search_documents`)
1. MCP client (Claude Desktop, an agent) → **Front Door/WAF** → **APIM `/mcp/`** with a bearer token.
2. APIM sees the `Authorization` header, so the **authenticated branch** runs: `validate-jwt`, then a **rate limit keyed by the token subject**, overwrite `X-Auth-Groups` with the `groups` claim (**object IDs**), and **delete the inbound `Authorization` header**. `override` means a client-supplied `X-Auth-Groups` never survives.
3. APIM → **MCP** (POST for JSON-RPC; GET holds the SSE stream, forwarded unbuffered).
4. MCP maps the object IDs back to group names via **`GROUP_MAP`**, dropping anything unmapped, and **embeds the query text**.
5. MCP builds a Weaviate `where` filter: `securityGroups ContainsAny [user groups]`. **Fail closed** — no groups ⇒ an empty result, never an unfiltered one.
6. MCP → **Weaviate** `nearVector` + `where` (data read from the **mounted volume**).
7. Weaviate returns **only authorized chunks**; MCP → APIM → client.

### Flow B — Authenticated Ingest (`/ingest`)
1. Client with an **`Ingest.Write`** role in its token → APIM `/ingest`.
2. APIM applies the **moderate per-user rate limit**, runs `validate-jwt`, and **rejects (403)** if the `roles` claim lacks `Ingest.Write`.
3. APIM → MCP with documents + vectors + access metadata.
4. MCP validates/normalizes metadata (defaults `isPublic=false`, stamps access labels), then **upserts** objects into Weaviate.
5. Weaviate **persists to the mounted volume**; MCP returns the result.

### Flow C — Anonymous Retrieval (MCP `/mcp/`, no token)
1. Anonymous MCP client → **Front Door/WAF** → APIM `/mcp/`. **No `Authorization` header.**
2. APIM takes the **anonymous branch**: a **stricter per-IP rate limit** plus a daily quota, no JWT validation, and it **deletes `X-Auth-Groups`** so a caller can't assert one.
3. APIM → **MCP** — the same server and the same two tools an authenticated caller sees.
4. If the client calls `search_public_documents`, MCP **forcibly** applies `isPublic == true` (the tool takes no request context, so no header can widen it) → only public chunks.
5. If the client instead calls `search_documents`, MCP finds **no groups** in the (stripped) header and **fails closed to an empty result** — the tool is reachable but returns nothing.
6. MCP → Weaviate `nearVector` + `where` → APIM → client.

---

## 3. Mermaid Architecture Diagram

```mermaid
flowchart TB
    Client(["🧑‍💻 Authenticated Client"])
    PublicClient(["🌍 Public / Anonymous Client"])

    subgraph Edge["🌐 Edge Layer"]
        direction LR
        AFD["🛡️ Azure Front Door + WAF"]
        APIM["🚪 Azure API Management<br/>2 Routes • Per-Route Rate Limits<br/>Optional JWT on /mcp/ • Claim Extraction<br/>Only permitted caller of MCP (IP allow-list)"]
    end

    subgraph Identity["🔐 Identity Layer"]
        Entra["🪪 Microsoft Entra ID<br/>OAuth2 / OIDC / SSO<br/>Issues group / role claims"]
    end

    subgraph MCP["🔧 MCP Layer"]
        MCPServer["📦 MCP Service — Azure Container Apps<br/>/mcp/ server: search_documents + search_public_documents<br/>REST /ingest + /health • Embeds queries<br/>Builds where-filters • Fails closed<br/>No Identity • No RBAC ownership"]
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

    APIM -->|"① /mcp/ + token — Authenticated<br/>Query Text + X-Auth-Groups (object IDs)<br/>Rate Limit: standard, per token subject"| MCPServer
    APIM -->|"② /mcp/ no token — Anonymous<br/>Query Text, X-Auth-Groups stripped<br/>Rate Limit: STRICTER, per IP"| MCPServer
    APIM -->|"③ /ingest — REST, Auth + Ingest.Write role<br/>Docs + Vectors + Metadata<br/>Rate Limit: moderate, per token subject"| MCPServer

    MCPServer -.->|"Embed query text"| Jina["🧠 Jina Embeddings API"]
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
    class KeyVault,Monitor,Jina ops
    class Client,PublicClient client
```

**Guarantees visible in the diagram:**
- MCP has **no edge to Entra ID** — it never validates identity; it only translates the APIM-supplied context.
- The anonymous branch of `/mcp/` is on a **stricter, per-IP** limit and carries **no auth context** (`X-Auth-Groups` deleted).
- Both callers reach the **same tools**; `search_documents` returns nothing without groups, so the anonymous branch can't read protected content even though the tool is visible.
- **APIM is the only arrow into MCP** — the IP allow-list makes that structural, not just conventional.
- Weaviate persists to a **mounted managed disk**; MCP is its only client.

---

## 4. Security Considerations

**Authentication.** Entra ID issues OAuth2/OIDC tokens. On `/ingest`, `validate-jwt` is always required. On `/mcp/`, authentication is **optional**: APIM validates a token only if an `Authorization` header is present, and otherwise serves the request anonymously. A present-but-invalid token still fails with 401 — the anonymous path is for callers who send *no* token, not for callers who send a bad one. The anonymous path is compensated by a stricter per-IP rate limit and a daily quota.

**Authorization.** Entra ID decides group/role membership; APIM forwards it. `/mcp/` uses the user's `groups`; `/ingest` requires the `Ingest.Write` **app role** (APIM returns 403 if absent). MCP never invents or stores roles.

**Groups are object IDs, not names.** The Entra `groups` claim carries group **object IDs**; documents are tagged with readable names. `GROUP_MAP` translates. This is not cosmetic: unmapped, the IDs reach `ContainsAny` and match nothing, so every authorized user silently gets zero results — fail-closed, but broken. The map is generated by terraform from the groups it creates. It also means only **known** IDs are honored, so a bare group *name* asserted by a caller is dropped rather than trusted.

**Where RBAC is evaluated.** Authentication + claim/role checks at **APIM**; translation of context → Weaviate `where` filter at **MCP** (a mechanical mapping of token-derived values, not a role decision).

**Metadata filtering.** Every object carries access properties (`securityGroups`, `department`, `projects`, `sensitivityLabel`, `isPublic`). At query time these become a Weaviate `where` filter evaluated **inside Weaviate**, so unauthorized objects are structurally excluded regardless of similarity.

**Fail-closed retrieval — the critical control.** With one shared endpoint, an anonymous caller can *see and call* `search_documents`; the control is that it returns **nothing** without groups. Two things must hold together: (1) `search_documents` returns an empty result whenever the resolved group list is empty — no groups, no unfiltered fallback; and (2) APIM **deletes `X-Auth-Groups`** on the anonymous branch, so a caller can't supply their own. `search_public_documents` is independently safe: it **forcibly** sets `isPublic == true` and takes **no request context**, so no header can widen it. Since the tool-hiding layer of the earlier two-server design is gone, the empty-on-no-groups check is load-bearing and is covered directly by tests.

**Ingest endpoint hardening.** Role-gated (`Ingest.Write`); MCP validates/normalizes metadata, defaults `isPublic=false`, and only marks content public deliberately. Consider payload size limits and schema validation to prevent poisoning.

**Weaviate hardening.** Weaviate runs with **anonymous access disabled** and **API-key auth**; the key lives in **Key Vault**. Weaviate has **no public IP** and is reachable only from MCP over the private VNet. The **managed disk is encrypted at rest** (add CMK for stricter compliance).

**Header trust boundary.** MCP trusts `X-Auth-Groups` **only because APIM is the only caller that can reach it.** That has to be enforced, not assumed: with `private_networking = true` the ingress is internal (the strong form); with `false` the Container App has public ingress but an **IP allow-list admitting only APIM's gateway IP**. Group object IDs are **not secrets** — terraform outputs them — so `GROUP_MAP` narrows what a direct caller could assert but was never a substitute for keeping them out. Never expose MCP or Weaviate publicly.

**Query text leaves the tenant.** The MCP tools embed via the **Jina API**, so query text is sent to a third party. That is a deliberate trade for retrieval quality and zero embedding infrastructure. Where the queries themselves are sensitive, swap in a self-hosted embedder — the provider is pluggable behind one module.

---

## 5. Deployment Recommendation

**Weaviate hosting + volume (pick one):**
1. **VM/VMSS + Premium SSD Managed Disk (recommended, literal "Docker + mounted volume").** Docker runs Weaviate with a bind-mount to the disk mounted at `/var/lib/weaviate`. Best block-storage performance; simple.
2. **AKS StatefulSet + Azure Disk PVC.** Orchestrated, self-healing, rolling upgrades; best for scale/HA.
3. **Container Apps + Azure Files (NFS Premium).** Serverless, but single-ingress-port + file-storage caveats — dev/light use.

**Sizing.** Weaviate keeps the vector index largely in RAM (≈ vectors × dimensions × 4 bytes + overhead). Start with **2 vCPU / 8–16 GB RAM** (e.g., `Standard_D2s_v5`/`D4s_v5`) and a **Premium SSD** sized to your corpus (e.g., P6/P10). Scale RAM with object count.

**Networking.** Hub-spoke VNet: APIM (Premium if VNet-injected) in the edge spoke; MCP (Container Apps, internal ingress) in the compute spoke; **Weaviate VM with no public IP** + storage/Key Vault via **Private Endpoints** in the data spoke. NSGs deny-by-default; allow only APIM→MCP and MCP→Weaviate(8080/50051)→Key Vault.

**High availability.** VMSS or **AKS multi-node Weaviate cluster** (replication factor ≥ 2) for query HA; snapshot the managed disk on a schedule and/or use **Weaviate's backup module to Azure Blob** for point-in-time recovery. APIM Premium multi-region + Front Door for global failover.

**Scalability.** MCP scales via KEDA (HTTP concurrency). Weaviate scales vertically (RAM) and horizontally (cluster/sharding). Anonymous traffic on `/mcp/` is held to its own stricter per-IP limit so it can't starve authenticated users. Note MCP sessions are **stateful and sticky to a replica**, and `search_*` calls block on the embedding API — size concurrency for that round trip, not just Weaviate's.

**Cost optimization.** Self-hosting Weaviate replaces the fixed AI Search unit fee with **VM + disk** (often cheaper, but you own the ops). Use **burstable B-series** VMs in dev, scale-to-zero MCP in non-prod, APIM Developer/Standard unless VNet injection forces Premium, and set Log Analytics retention + budgets. Snapshot rather than run duplicate DBs for backup.

---

*Identity (Entra ID), authorization handoff (APIM), retrieval/ingest execution (MCP), and vector storage (self-hosted Weaviate on a mounted disk) stay strictly separated. Retrieval is MCP-only on a single endpoint, so the RBAC filter has exactly one implementation. Anonymous callers reach the same endpoint with their auth context stripped; `search_documents` fails closed to empty and `search_public_documents` is hard-limited to public content — so no single component, route, or check can grant unauthorized access.*
