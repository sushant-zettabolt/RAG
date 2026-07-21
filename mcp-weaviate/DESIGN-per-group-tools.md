# Design — Per-Group Tool RBAC (`image_spec.png`, section 5)

**Status:** implemented on branch `feat/per-group-tool-rbac`. See §8 for the files that
changed. Decisions taken: §7.1 substantive (group tools do a scoped search), §7.2 the
tool re-checks membership, §7.3 the tool name is the group name (spec-literal).

> **Follow-on:** this doc covers the *resource* side (the mounts and the 401/403 gate) with
> hand-minted Entra tokens. `DESIGN-oauth-workos.md` (branch `feat/mcp-oauth-entra-bridge`)
> adds a real browser-SSO login in front of it via WorkOS AuthKit, gated on
> `var.workos_issuer` — the per-group mounts here are unchanged; only the token issuer APIM
> trusts and the `GROUP_MAP` handling differ.

## 1. The spec, restated

From the team lead, with "method" read as **MCP tool** (not HTTP method, not JSON-RPC method):

| Tool | Auth required | Caller's membership | Response |
|---|---|---|---|
| `public` | none | any, or anonymous | `200` — whatever `public` returns |
| `UG1` | Bearer token | in `UG1` | `200` — "You are part of UG1" |
| `UG1` | Bearer token | in `UG2`/`UG3`/`UG4` only | `403` — "You are forbidden from using this method" |
| `UG1` | Bearer token | token missing or invalid | `401` — authenticate first |
| `UG2`…`UG4` | Bearer token | same pattern against their own group | mirrors the rows above |

Five tools. Four require authentication and each enforces its **own** group. A `UG1` member calling `UG2` gets `403`.

This is a **conformance target for the authorization plumbing**. The success body ("You are part of UG1") and the `public` row ("whatever `public` returns") tell us the *body* is not what's being specified — the **status code** is. See §7.1.

## 2. The one constraint that dictates the whole design

Two facts from the current implementation collide with the spec:

1. **APIM can only enforce what it can see.** It gates on URL + headers. The tool name lives in the JSON-RPC request *body*, which the gateway does not parse.
2. **An MCP tool cannot return 401 or 403.** By the time a tool function runs, HTTP has already succeeded. Tool failures come back as `200` with `{"result": {"isError": true}}`.

So on today's single `/mcp/` mount, the spec is **unimplementable**: nothing in the stack is in a position to say 403.

The resolution follows directly:

> **Put the group in the URL.**
> One tool per group → one mount per tool → one path per group → APIM can finally see which group is being addressed, and answer with a real `401`/`403` before the request ever reaches Python.

The reinterpretation *is* what unlocks the spec. "Method = tool" gives each tool an address, and an address is the one thing a gateway can act on.

## 3. Architecture — per-group design

Every Azure component and what it does. `<sfx>` = `substr(md5(rg.id),0,6)`. Posture:
`private_networking=false`, `enable_front_door=false`.

`UG2`/`UG3`/`UG4` are collapsed into one box each — byte-identical to `UG1` with a
different GUID. Arrows are numbered; **full payload shapes are in §3.1.**

```mermaid
flowchart TB
    subgraph NET["🌐 Public Internet"]
        CLI["<b>MCP Client</b><br/>LLM agent / mcp_curl.sh<br/>⚠️ opens 5 sessions — one per mount"]
        JINA["<b>api.jina.ai</b><br/>third-party embedder"]
        CRW["<b>cr.weaviate.io</b><br/>image registry"]
    end

    subgraph ENTRA["🔑 Entra ID — tenant scope, NOT in the RG"]
        APP["<b>mcpwv-api</b> · app registration<br/>api://client_id<br/>group_membership_claims=SecurityGroup<br/>app_role: Ingest.Write"]
        GRP["<b>mcpwv-UG1 … mcpwv-UG4</b><br/>security groups<br/>for_each var.security_groups"]
        JWKS["<b>JWKS / OIDC metadata</b><br/>login.microsoftonline.com"]
    end

    subgraph RG["📦 Resource Group — mcpwv-rg · centralindia"]
        AFD["<b>mcpwv-afd</b> · Front Door<br/>⚠️ count=0 — stub, no route"]

        subgraph APIMBOX["<b>mcpwv-apim-&lt;sfx&gt;</b> · APIM Developer_1 · ~$50/mo · PEP 1 · ⚠️ NOT VNet-injected"]
            POL0["<b>/mcp/public/</b> × POST,GET,DELETE<br/>pol-public.xml.tftpl<br/>no validate-jwt<br/>10/min per IP · quota 500/day<br/>X-Auth-Groups DELETED"]
            POL1["<b>/mcp/UG1/</b> × POST,GET,DELETE<br/>pol-group.xml.tftpl(UG1 guid)<br/>validate-jwt fails → <b>401</b><br/>groups ∌ UG1 guid → <b>403</b><br/>100/min per jwt.sub<br/>X-Auth-Groups := groups claim"]
            POLN["<b>/mcp/UG2/ /mcp/UG3/ /mcp/UG4/</b><br/>identical · own guid each<br/>= 9 more operations"]
            POLI["<b>/ingest</b> POST<br/>pol-ingest.xml.tftpl<br/>roles ∌ Ingest.Write → 403"]
        end

        subgraph VNET["🔒 mcpwv-vnet · 10.40.0.0/16"]
            subgraph SNACA["snet-aca · 10.40.2.0/23"]
                CAE["<b>mcpwv-cae</b> · Container Apps Env<br/>infrastructure_subnet_id=snet-aca<br/>internal_load_balancer_enabled=false"]
                subgraph CABOX["<b>mcpwv-mcp</b> · Container App · PEP 2 · 0.5 vCPU / 1Gi · replicas 1–10 · :8090"]
                    MNT0["mount <b>/mcp/public</b> → MCPServer<br/>tool: public<br/>filter isPublic == true (hard-coded)"]
                    MNT1["mount <b>/mcp/UG1</b> → MCPServer<br/>tool: UG1<br/>resolve_groups ∌ 'UG1' → fail closed<br/>filter securityGroups contains_any ['UG1']"]
                    MNTN["mounts <b>/mcp/UG2 /mcp/UG3 /mcp/UG4</b><br/>identical · own group each<br/>5 session managers · AsyncExitStack"]
                end
            end

            subgraph SNWV["snet-weaviate · 10.40.4.0/24"]
                NSG["<b>mcpwv-nsg-weaviate</b><br/>100 Allow 10.40.2.0/23 → tcp 8080,50051<br/>4096 Deny * inbound"]
                VM["<b>mcpwv-weaviate-vm</b> · D2s_v5 · Ubuntu 24.04<br/>nic static <b>10.40.4.10</b> · no public IP<br/>weaviate:1.27.0 · DocumentChunk<br/>Vectorizer.none()"]
                DSK["os disk Premium_LRS<br/>+ mcpwv-weaviate-data 128GB lun0<br/>⚠️ no snapshot / no backup"]
            end

            SNPEP["snet-pep · 10.40.5.0/24<br/>⚠️ EMPTY — no private endpoint exists"]
        end

        ACR["<b>mcpwvacr&lt;sfx&gt;</b> · Container Registry<br/>Basic · admin_enabled=false"]
        KV["<b>mcpwvkv&lt;sfx&gt;</b> · Key Vault · standard · RBAC<br/>weaviate-api-key · jina-api-key"]
        MI["<b>mcpwv-mcp-mi</b> · User-Assigned MI<br/>AcrPull on ACR · KV Secrets User on KV"]
        LAW["<b>mcpwv-law</b> · Log Analytics · 30d"]
        APPI["<b>mcpwv-appi</b> · App Insights"]
        BUD["<b>mcpwv-budget</b> · $300/mo · 80% / 100%"]
    end

    APP -.->|"⓪ token issued<br/>groups:[guid,…]"| CLI
    APP --> GRP
    CLI ==>|"① POST /mcp/UG1/ + Bearer JWT<br/>JSON-RPC tools/call name:'UG1'"| POL1
    CLI -->|"② POST /mcp/public/<br/>no Authorization header"| POL0
    CLI -.->|"③ POST /ingest<br/>roles:['Ingest.Write']"| POLI
    POL1 -.->|"④ JWKS<br/><b>CACHED — 0 calls/request</b>"| JWKS

    POL1 ==>|"⑤ ⚠️ <b>OVER THE PUBLIC INTERNET</b><br/>X-Auth-Groups: 'guid,guid'<br/>Authorization deleted<br/>IP-allowlisted to APIM"| MNT1
    POL0 -->|"⑥ X-Auth-Groups absent"| MNT0
    POLN --> MNTN

    GRP -.->|"⑦ <b>DEPLOY TIME</b> (terraform)<br/>GROUP_MAP='guid=UG1,guid=UG2,…'"| CABOX

    MNT1 ==>|"⑧ embed query<br/>← float32[1024]"| JINA
    MNT1 ==>|"⑨ gRPC :50051 near_vector<br/>filter contains_any['UG1']"| VM
    MNT0 -->|"⑩ gRPC :50051<br/>filter isPublic==true"| VM
    NSG -.->|"permits ⑨⑩, denies rest"| VM
    VM --- DSK
    VM -.->|"⑪ cloud-init pull"| CRW

    CABOX -.->|"⑫ <b>AT BOOT</b> · secret refs via MI"| KV
    CABOX -.->|"⑬ image pull via MI"| ACR
    MI -.->|"AcrPull"| ACR
    MI -.->|"KV Secrets User"| KV
    CABOX -.->|"telemetry"| APPI
    CAE -.->|"stdout/stderr"| LAW
    APPI --> LAW
    AFD -.->|"disabled"| APIMBOX

    style POL1 fill:#1e3a5f,color:#fff
    style POL0 fill:#1e3a5f,color:#fff
    style MNT1 fill:#1e3a5f,color:#fff
    style MNT0 fill:#1e3a5f,color:#fff
    style VM fill:#4a1e5f,color:#fff
    style NSG fill:#14532d,color:#fff
    style SNPEP fill:#78350f,color:#fff
    style AFD fill:#78350f,color:#fff
    style DSK fill:#78350f,color:#fff
```

### 3.1 What flows on each arrow

| # | Hop | When | Data & shape |
|---|---|---|---|
| ⓪ | Entra → Client | out of band | JWT (RS256). Payload: `{aud:"api://<client_id>", iss:"https://sts.windows.net/<tenant>/", sub:str, exp:int, groups:[guid,…], roles:[str]}` |
| ① | Client → APIM | runtime | `POST /mcp/UG1/` HTTPS 443, `Authorization: Bearer eyJ…`, `Mcp-Session-Id: uuid`. Body: JSON-RPC 2.0 `{id:int, method:"tools/call", params:{name:"UG1", arguments:{query:str, k:int 1..50}}}` |
| ② | Client → APIM | runtime | Same shape, `name:"public"`, **no `Authorization` header** |
| ③ | Client → APIM | runtime | `POST /ingest` — `{items:[{content:str, vector:float32[1024], department:str, securityGroups:[str], projects:[str], sensitivityLabel:str, isPublic:bool}]}`, `len 1..500` |
| ④ | APIM → Entra | **cached** | `{keys:[{kid, kty:"RSA", n, e}]}` — **zero calls per request** |
| ⑤ | APIM → Container App | runtime | JSON-RPC body unchanged. `Authorization` **deleted**, `X-Auth-Groups: "<guid>,<guid>"` (comma-joined str). Target is the **public** FQDN `mcpwv-mcp.<env>.centralindia.azurecontainerapps.io` |
| ⑥ | APIM → Container App | runtime | Same, `X-Auth-Groups` **absent** (deleted) |
| ⑦ | Entra groups → env | **deploy** | `GROUP_MAP="<guid>=UG1,<guid>=UG2,…"` — `mcp.tf:102` joins over `azuread_group.security`. **A new group needs a re-apply + revision, not a reload.** |
| ⑧ | App ⇄ Jina | runtime | → `{model:"jina-embeddings-v3", task:"retrieval.query", dimensions:1024, input:[str]}` ← `{data:[{embedding: float32[1024]}]}` |
| ⑨ | App ⇄ Weaviate | runtime | → `near_vector`: `vector float32[1024]`, `limit k`, `filters: securityGroups contains_any ["UG1"]` ← `[{content:str, department:str, projects:[str], sensitivityLabel:str}] × ≤k` |
| ⑩ | App ⇄ Weaviate | runtime | → same, `filters: isPublic == true` ← `[{content:str, department:str}] × ≤k` |
| ⑪ | VM → cr.weaviate.io | VM boot | cloud-init `docker pull` — OCI manifest + layer blobs |
| ⑫ | App → Key Vault | container boot | ACA resolves secret refs via MI → `WEAVIATE_API_KEY`(str 40), `JINA_API_KEY`(str) as env |
| ⑬ | App → ACR | container boot | `docker pull mcp-service:v1` via MI — OCI manifest + layers |

Full resource inventory, costs and the `private_networking` trap: **`ARCHITECTURE.md`**.

### 3.2 What changes versus today

Only two boxes. **No new Azure resources** — same VNet, NSG, VM, disks, ACR, Key Vault,
managed identity, Log Analytics, budget.

| Box | Today | Per-group |
|---|---|---|
| `mcpwv-apim-<sfx>` | 4 ops, 2 policies | **16 ops**, 3 policies — all `for_each`-generated |
| `mcpwv-mcp` | 1 mount, 2 tools | **5 mounts**, 1 tool each, 5 session managers |
| `mcpwv-UG1..UG4` | `["Finance","Legal"]` | `security_groups = ["UG1","UG2","UG3","UG4"]` |

### 3.3 Four things worth noticing

- **⑤ leaves Azure's private space.** APIM has no `virtual_network_configuration` in
  `apim.tf`, and `service_url` is the Container App's *public* FQDN. The VNet protects
  **only Weaviate**; the Container App is a public endpoint behind an IP allowlist.
- **⑧ is on the hot path.** Every search calls a third party before Weaviate is touched.
  Jina down = retrieval down. Unchanged by this redesign — just now impossible to miss.
- **⑦ is deploy-time, not runtime.** `GROUP_MAP` is baked into the container's env by
  `terraform apply`; a fifth group means a re-apply and a new revision.
- **① carries the group twice** — in the URL (APIM enforces it) and in `params.name` (the
  SDK routes on it). See §7.4 for why a mismatch is not a bypass.

## 4. Where each status code comes from

The `POL1` box in the §3 diagram — **every status code in the spec is decided inside APIM**,
on arrow ①, before Python is reached. That is the whole point of putting the group in the URL.

Two changes versus `pol-mcp.xml.tftpl` today:

- **`<validate-jwt>` is no longer wrapped in `<choose>`.** On a group mount, auth is mandatory — a missing token is `401`, not a fall-through to anonymous. (This is exactly `pol-ingest.xml.tftpl`'s posture.)
- **A new membership check** compares the `groups` claim against *this mount's* group GUID and returns `403`. Structurally identical to the `Ingest.Write` role check in `pol-ingest.xml.tftpl:14-21` — that policy is the working precedent for the whole §4 gate.

`pol-public.xml.tftpl` keeps the anonymous branch of today's policy: per-IP rate limit, daily quota, `X-Auth-Groups` deleted.

## 5. Spec conformance trace

| # | Request | Result | Produced by |
|---|---|---|---|
| 1 | `public`, no token | `200` | `pol-public` — no JWT check at all |
| 2 | `UG1`, valid token, in UG1 | `200` | passes both gates |
| 3 | `UG1`, valid token, in UG2 only | **`403`** | `pol-group` membership check |
| 4 | `UG1`, no token | **`401`** | `validate-jwt` unwrapped |
| 5 | `UG1`, invalid/expired token | **`401`** | `validate-jwt` |
| 6 | `UG1`, valid token, in UG1+UG3 | `200` | claim contains UG1's guid |
| 7 | `UG3`, valid token, in UG1+UG3 | `200` | separate mount, own check |

All five spec rows satisfied **literally**, with real HTTP status codes. No `isError` smuggling.

## 6. What it costs

Honest accounting of what this buys and breaks.

### 6.1 `tools/list` fragments — the big one

Each mount is a **separate MCP server with its own session**. `/mcp/UG1/` lists exactly one tool: `UG1`. A client that wants to see all five must open **five MCP connections**.

Today one connection shows both tools. This is the real price of putting the group in the URL, and it's a genuine MCP-idiom violation: MCP expects one server to advertise a capability set, not a fleet of single-tool servers behind a naming convention.

It is also **unavoidable** if you want true `403`s. The gateway cannot gate on a tool name it cannot see, and a tool cannot gate on itself with an HTTP status. Pick one.

### 6.2 Terraform surface grows, but only by `for_each`

`var.security_groups` is *already* the single source that generates `azuread_group.security` (`identity.tf:31`) and `GROUP_MAP` (`mcp.tf:102`). It would now also generate the mounts, the operations, and the policies. Set it to `["UG1","UG2","UG3","UG4"]` and the whole surface expands from that one list — nothing hand-written, nothing to drift.

APIM operations: `(4 groups + 1 public) × 3 verbs (POST/GET/DELETE) + 1 ingest` = **16**, up from 4. All generated.

### 6.3 Five session managers

`main.py:35` enters one session manager. Five mounts need five, via `AsyncExitStack`. Mechanical, but it's the thing most likely to break the boot if done carelessly.

### 6.4 `contains_any`'s OR-merge is gone

Today a Finance+Legal user gets one merged, ranked top-k across both. Under this design they call `UG1` and get only UG1 content, then call `UG3` separately. **Cross-group ranking disappears** — no single call can rank a UG1 chunk against a UG3 chunk.

Arguably that's what the spec wants (one method = one group's data). Worth naming out loud, because it is a real retrieval-quality regression and nobody asked for it explicitly.

### 6.5 Agent UX: 403s become normal

An LLM client sees `UG1`…`UG4` and has no way to know which it's entitled to until it tries. Exploration *will* generate 403s. Today's design never does this — the caller has one tool and gets what they're allowed. Not a blocker; a behaviour change the lead should expect to see in logs.

### 6.6 Unchanged: staleness

Everything from the group-claim staleness analysis still applies. `validate-jwt` is offline; the token is a snapshot. A user removed from UG1 keeps passing the §4 membership check until their token expires (~60–90 min). This design does not make that better **or worse** — but note the 403 now depends on the claim, so the stale window is now visible as *wrongly granted 200s* on a group mount.

## 7. Open questions for the lead

### 7.1 What does a group tool actually return?

The spec says `200` — "You are part of UG1". Taken literally, the tool returns a **string** and does no retrieval — a pure RBAC demo.

But this is a retrieval service. Two readings:

- **Literal**: tool returns `"You are part of UG1"`. Satisfies the spec exactly; the service does nothing useful.
- **Substantive**: tool does a group-scoped `near_vector` search, filtered to `securityGroups contains UG1`. Spec's *status codes* all still hold; only the body differs — and the spec explicitly hand-waves the body ("whatever `/public` returns").

**Recommendation: substantive.** The spec pins the gate, not the payload. Design it so the body is pluggable and this stays a one-line decision.

### 7.2 Does the tool still check groups, given APIM already did?

If APIM proved membership before routing to `/mcp/UG1/`, the tool *could* hard-code `UG1` and skip `resolve_groups`.

**Recommendation: keep the check** (the amber box in §4). The container app is directly reachable by anything inside the VNet; the second PEP is what makes "APIM was bypassed" a non-event rather than a breach. It costs one dict lookup.

### 7.3 Tool naming — resolved

Spec says `UG1`, which carries no semantics for an LLM. The **name** must stay `UG1` (the
path, the APIM 403 check, and the SDK registry are all keyed on it — §7.4), but the
**description** an agent routes on is free. So each group tool now advertises its domain:
`topics.py` maps `UG1→Finance`, `UG2→Legal`, `UG3→Engineering`, `UG4→IT & Security Ops`,
and `_describe()` builds a description leading with that domain and the kinds of questions
it answers. The same file seeds on-theme sample chunks, so an agent picks the right tool
from *what it holds* — no "call the UG1 tool" needed — and gets useful results. A group not
listed in `topics.py` falls back to the generic name-only description. This resolves the
open question without touching the RBAC identifier.

### 7.4 The group is encoded twice — can they disagree?

Arrow ① carries the group in **two** places:

- the **URL** `/mcp/UG1/` — what APIM gates on (it cannot see anything else)
- `params.name = "UG1"` — what the MCP SDK routes on (APIM cannot see this)

So the obvious review question: **can a UG1 member POST to `/mcp/UG1/` with
`params.name = "UG2"` and reach UG2's data?**

**No — and it costs nothing to prevent.** Each mount is its own `MCPServer` with exactly
**one** tool registered. The server at `/mcp/UG1/` has no `UG2` entry in its registry, so
the call dies at SDK lookup with an unknown-tool error. There is no handler to reach.
The registry *is* the enforcement, for free.

Worth stating explicitly in the doc because it is the first thing anyone will ask about a
design that puts authorization in the URL, and the answer is reassuring: **APIM gates the
path, the SDK gates the name, and a mismatch satisfies neither.**

The one real consequence is diagnostics — a client that gets the path right and the name
wrong sees "unknown tool: UG2" rather than something explanatory. Cheap to improve later;
not a correctness issue.

## 8. Files that changed

| File | Change |
|---|---|
| `terraform/templates/pol-group.xml.tftpl` | **new** — mandatory JWT (401) + per-group membership check (403) |
| `terraform/templates/pol-public.xml.tftpl` | **new** — anonymous branch of the old `pol-mcp` |
| `terraform/templates/pol-mcp.xml.tftpl` | **deleted** (superseded) |
| `terraform/apim.tf` | `local.ops` is now `setproduct(groups, verbs)` + public × verbs + ingest; each op carries its own `vars` (incl. its group's object ID) |
| `terraform/mcp.tf` | new `MCP_GROUPS` env = `join(",", var.security_groups)` |
| `terraform/terraform.tfvars` | `security_groups = ["UG1","UG2","UG3","UG4"]` |
| `mcp/app/mcp_server.py` | `build_servers()` factory: one `MCPServer` + one tool per group, plus `public`; `_describe()` builds a domain-led description from `topics.py` (§7.3) |
| `mcp/app/topics.py` | **new** — one source of truth for each group's domain (label/blurb/keywords) + sample chunks; read by both the tool descriptions and the seed |
| `mcp/app/main.py` | loop-mount every server; `AsyncExitStack` enters each session manager |
| `local/docker-compose.yml` | `MCP_GROUPS` default `UG1,UG2,UG3,UG4` (matches the seed and `var.security_groups`) |
| `mcp/app/seed.py` | one doc per group, tagged + `department` = `UG1`…`UG4` |
| `tests/conftest.py` | `auth(<group>)` — the role name IS the group name |
| `tests/config.yaml(.example)` | `bearer_token_ug1`…`ug4` in prod mode |
| `tests/test_mcp.py`, `mcp/app/verify.py` | per-mount isolation; wrong-group fail-closed; `§7.4` mismatch |
| `tests/test_auth.py` | same mapping logic, group names `UG1`/`UG2` |
| `terraform/variables.tf` | `security_groups` default now `UG1`…`UG4` |
| `mcp_curl.sh` | handshake takes a `<mount>` argument |

`auth.py`'s `resolve_groups` is **unchanged** — it already does exactly what §7.2 needs.
Local and cloud now use the **same** group names (`UG1`…`UG4`) everywhere.

---
*Implemented and verified against the local stack on `feat/per-group-tool-rbac`.*
