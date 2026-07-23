# Learning Map — What This Project Teaches (and What It Doesn't)

A map from each **subpart of this project** to the **concepts you actually learn** by
building/understanding it — plus an honest list of what this project **cannot** teach you,
and the concrete competencies you **walk away with** once it's complete.

Scope reminder: this repo is a **retrieval-only, RBAC-gated vector search service** —
MCP endpoint for search (auth + public), REST for ingest/health, Weaviate for vectors,
Entra + APIM for identity and the gateway, all provisioned by Terraform on Azure. It is
**not** a full RAG chatbot; there is no answer-generation, no document parsing, no chunking.

---

## 1. Subpart → Learning topics

| # | Project subpart | Key files | What you learn from it |
|---|---|---|---|
| 1 | **MCP server** | `mcp/app/mcp_server.py`, `main.py` (mount) | Model Context Protocol: tools, tool schemas, Streamable HTTP transport, JSON-RPC `initialize → initialized → tools/call` handshake, SSE responses, session IDs, `Context` header injection, `TransportSecuritySettings` / DNS-rebinding protection |
| 2 | **RBAC & auth logic** | `mcp/app/auth.py`, `mcp_server.py` (`_groups`) | Claims-to-data mapping (Entra group **object-IDs → names**), **fail-closed** design, the **header trust boundary** (why the app can't trust `X-Auth-Groups` unless the gateway sets it), least-privilege filtering |
| 3 | **REST API layer** | `main.py` | FastAPI, Pydantic models & validation (`Field(min_length/max_length)`), `lifespan` startup/shutdown, fail-at-boot vs fail-per-request, HTTP status semantics (403/422) |
| 4 | **Embeddings** | `mcp/app/embedding.py` | Vector embeddings as a concept, **provider abstraction**, the Jina API (Bearer auth, **task-aware** query vs passage, `dimensions`), why **ingest and query must share one model + width**, config validation |
| 5 | **Vector database** | `mcp/app/weaviate_client.py`, `seed.py` | Weaviate: collections/schema, `Vectorizer.none()` (bring-your-own-vectors), **`near_vector` similarity search**, server-side **filters** (`contains_any`, `equal`), **batch ingest** with per-object error collection, retry-on-connect |
| 6 | **APIM policies** | `terraform/templates/pol-*.xml.tftpl`, `apim.tf` | API gateway pattern: **`validate-jwt`** (Entra, or WorkOS), **mandatory per-group 401/403** vs an **anonymous** public policy, `for_each`-generated per-operation policies, **`rate-limit-by-key`** & **`quota-by-key`**, header **injection/stripping** as a security control, routing all 3 MCP verbs, the RFC 9728 `WWW-Authenticate` → protected-resource-metadata handshake, and — on the shim path — a gateway that does **no local JWT validation at all**: `send-request` introspection, `cache-lookup-value`/`cache-store-value`, and why the rate-limit key must be the introspected `sub` rather than a token that rotates every 15 min |
| 7 | **Infrastructure as Code** | all `terraform/*.tf` | Terraform: providers, resources, `for_each`/`toset`, `dynamic` blocks, `templatefile`, `lifecycle { precondition }`, `locals`, outputs, state; one-command `apply`/`destroy` |
| 8 | **Identity & Entra** | `terraform/identity.tf`, `IDENTITY-AND-ONBOARDING.md` | App registration, **app roles** vs **security groups** and why roles win here (plain-string claim, no ~200-group cliff, no P1 licence for per-user assignment), the application-object/service-principal split, `appRoleAssignments` via Graph, **pre-authorized clients** (`AADSTS65001`), the **v1 vs v2 access-token split** (`iss`/`aud` differ — `requested_access_token_version`), **user-assigned managed identity**, RBAC **role assignments** (AcrPull, Key Vault) |
| 8b | **Building an OAuth authorization server** | `entra-shim/app/*`, `DESIGN-oauth-entra-dcr-shim.md` | The half most projects never touch: **RFC 7591 DCR**, **RFC 8414** AS metadata (and its §3.1 path-insertion rule), **RFC 8252** native-app loopback/ephemeral-port rules, a **double-hop PKCE proxy** (two independent handshakes), **opaque tokens + introspection** as the price of real revocation, **refresh-token rotation with reuse detection** (current/previous hash, not a boolean), **envelope encryption** (per-record DEK wrapped by a Key-Vault KEK), consent + CSRF binding, and an append-only audit log |
| 9 | **Networking** | `terraform/network.tf` | VNet/subnet design, CIDR planning, **static private IP**, **NSGs**, private-endpoint subnet, public-vs-private posture toggle |
| 10 | **Secrets management** | `terraform/keyvault.tf` | Azure Key Vault, secrets vs config, **RBAC access model**, the `TF_VAR_… → Key Vault` flow (why the Jina key never touches git), optional private endpoint |
| 11 | **Serverless compute** | `terraform/mcp.tf` | Azure Container Apps: consumption model, min/max replicas & **scale-to-zero**, ingress, identity binding, pulling from ACR |
| 12 | **VM + stateful compute** | `terraform/weaviate.tf` | Linux VM provisioning, **cloud-init** (`custom_data`), attached **managed disks**, NIC, running a container on a VM, why stateful ≠ Container Apps |
| 13 | **Container registry & build** | `terraform/acr.tf` | ACR, `docker build/push`, image tags, AcrPull role, the build→registry→deploy chain |
| 14 | **Observability** | `terraform/monitoring.tf` | Log Analytics workspace, Application Insights, log retention as a cost knob |
| 15 | **Cost governance** | `terraform/budget.tf`, `terraform.tfvars` | Consumption budgets + email alerts, **hourly vs per-second billing**, reading SKUs for cost, teardown discipline |
| 16 | **Edge / CDN** | `terraform/frontdoor.tf` | Front Door concept: global anycast, WAF, DDoS at the edge, origin hiding (stubbed/optional here) |
| 17 | **Testing** | `tests/`, `mcp/app/verify.py` | `pytest` + `pytest-asyncio`, `monkeypatch`, testing an MCP client, RBAC-isolation assertions, smoke/verify vs unit tests, local-vs-prod test targeting |
| 18 | **Local/cloud parity & tooling** | `Makefile`, `local/docker-compose.yml`, `Dockerfile` | Docker Compose, dev/prod config via env, a Makefile as the single control surface, seeding, reproducible local stack |

---

## 2. What you WILL be able to claim after completing this

Concrete, defensible competencies — the payoff:

- **Stand up a secured API on Azure end-to-end with one `terraform apply`** — gateway, identity, compute, data, secrets, monitoring, all wired.
- **Implement identity-aware authorization**: validate Entra JWTs at a gateway, translate a `groups` claim into data-level filtering, and reason about the trust boundary between gateway and app.
- **Build and expose an MCP server** with real tools, understand its transport, and test it with a client.
- **Run bring-your-own-vector semantic search** in a vector DB, including the ingest/query model-matching trap.
- **Write APIM policies** for auth, rate-limiting, quotas, and header hygiene — including *optional* auth on one route.
- **Author non-trivial Terraform** (for_each, templates, preconditions, identities, networking) and read a cloud bill from the SKUs you chose.
- **Design for fail-closed security** and articulate *why* each control exists (the docs in this repo are half the lesson).
- **Build and operate an OAuth 2.1 authorization server**, not just consume one — implement DCR, PKCE, consent, rotation-with-reuse-detection and revocation, and defend the choice of opaque tokens over JWTs on revocability grounds.
- **Run a real identity lifecycle**: onboard a user, grant scoped access, reason about how fast a role change propagates, and offboard them completely (`IDENTITY-AND-ONBOARDING.md`).
- **Debug cloud-only failures** — the class of bug that unit tests and `terraform validate` cannot reach, and that only a live tenant surfaces (`DEPLOY-AND-TEST.md`'s gotchas table is nine of them).

---

## 3. What this project does NOT cover (won't learn here, even at 100%)

Grouped so you know exactly where the edges are.

### The AI/RAG pipeline (this is retrieval-only)
- **Answer generation / LLM synthesis** — no calls to an LLM, no prompt construction, no RAG "generate" step. This ends at *returning chunks*.
- **Document ingestion pipeline** — no PDF/HTML/Office parsing, OCR, or ETL. Ingest takes *already-clean text*.
- **Chunking strategies** — content arrives pre-chunked; you never learn splitting, overlap, or semantic chunking.
- **Embedding model training / fine-tuning** — you *call* Jina; you don't train, evaluate, or fine-tune an embedder.
- **Retrieval quality engineering** — no reranking, hybrid (BM25+vector) search, query expansion, or eval metrics (recall@k, MRR). Only raw `near_vector`.

### Data platform depth
- **Weaviate clustering / HA / sharding / replication** — single standalone node; no Raft cluster, no multi-node ops.
- **Backup, restore, disaster recovery** — none.
- **Schema migrations / data versioning** — schema is created once; no evolution story.

### Platform & ops depth
- **Kubernetes / AKS** — uses Container Apps + a VM, not k8s. No pods, Helm, operators.
- **CI/CD pipelines** — no GitHub Actions / Azure DevOps; deploy is a manual `make`. No automated test/build/release gates.
- **Autoscaling tuning, load testing, performance/latency work** — replica bounds exist but you never tune or benchmark them.
- **Advanced observability** — no distributed tracing, dashboards, alert rules, SLOs, or log queries beyond wiring the workspace.
- **Secret rotation automation** — you learn where secrets live, not automated rotation (Key Vault rotation policies, etc.).

### Networking & security depth
- **WAF rule authoring / DDoS tuning** — Front Door is a stub; you don't write custom WAF rules or tune protection.
- **Private DNS zones / private endpoints in anger** — scaffolded and toggle-able, not deeply exercised.
- **Zero-trust / mTLS / service mesh** — out of scope.

### Client & product side
- **The OAuth *client* half** — still not covered. The Entra DCR shim closed the *server* half completely: you hand-code DCR, PKCE verification, consent, token minting, rotation and introspection (`entra-shim/app/`, row 8b). But the client that initiates the flow is Claude Code's, not yours — you never write MSAL, a redirect handler, or a token cache. Building that is next-project #5 below.
- **User provisioning at scale** — you learn per-user App Role assignment via Graph, but not SCIM, not an IGA/joiner-mover-leaver pipeline, and not group-based role assignment (needs Entra P1). `assign_role.py` is point-in-time and add-only; there is no reconciliation loop.
- **Frontend / any UI** — there is no client application.
- **API product management** — APIM developer portal, products, subscriptions, versioning/revisions are unused.

### Cost & commercial
- **Reservations / savings plans / EA discounting** — you learn list-price reading and budgets, not commercial optimization.

---

## 4. Suggested next projects to close the biggest gaps

If you want the *full* picture, these are the highest-value follow-ons, roughly ordered:

1. **Add the "generate" half** → a real RAG: take these retrieved chunks, build a prompt, call an LLM. Learns: prompt construction, grounding, the client-side of MCP.
2. **Build the ingestion pipeline** → parse + chunk + embed real documents. Learns: ETL, chunking, embedding at scale.
3. **Add CI/CD** → GitHub Actions that lint, test, build the image, and `terraform plan` on PR. Learns: automated delivery.
4. **Make Weaviate HA** → a real multi-node cluster. Learns: stateful distributed systems on Azure.
5. **Build the auth client** → an MSAL app that logs a user in and calls this API. Closes the token-acquisition gap end-to-end.

---
*Grounded in the actual repo as of this branch. File references are clickable starting points, not exhaustive.*
