# Secure MCP + Weaviate on Azure

A service wrapping a self-hosted **Weaviate** vector database, serving
access-controlled document chunks through **two front doors onto the same data**.

**REST** — takes a pre-computed vector:

| Endpoint    | Auth                                | Purpose                          | Rate limit             |
|-------------|-------------------------------------|----------------------------------|------------------------|
| `/retrieve` | **Authenticated** (Entra JWT)       | RBAC-filtered chunk retrieval    | per user (default 100) |
| `/ingest`   | **Authenticated + `Ingest.Write`**  | Add docs/vectors/metadata        | per user (default 20)  |
| `/public`   | **Unauthenticated**                 | Public-only chunks for anonymous | per IP, stricter (10)  |

**MCP** (Model Context Protocol, Streamable HTTP at **`/mcp/`**) — takes text and
embeds it for you, so an MCP client (Claude Desktop, an agent) can call it directly:

| Tool                     | Auth                          | Purpose                             |
|--------------------------|-------------------------------|-------------------------------------|
| `search_documents`       | **Authenticated** (Entra JWT) | RBAC-filtered semantic search       |
| `search_public_documents`| **Unauthenticated**           | Public-only chunks for anonymous    |

Both surfaces resolve the caller's groups through the same code path and apply the
same Weaviate `where` filter — the MCP tools are not a way around the REST rules.
The tool surface is **read-only**: ingestion stays on REST behind `Ingest.Write`.

Security is layered: **authentication** at the edge (Entra ID + APIM),
**authorization context** extracted from the token by APIM, and the
**service as a pure Weaviate wrapper** that turns that context into a
Weaviate `where` filter. Unauthorized chunks are never returned — the filter is
enforced *inside* Weaviate. Every retrieval path **fails closed**: no
authorization context means no results, never all results.

See `../mcp-vectordb-architecture.md` for the full design rationale.

---

## Prerequisites

- **Local:** `docker` + `docker compose`, `make`, `curl`
- **Azure (human, manual):** `terraform >= 1.6`, `az` CLI (logged in via `az login`), `make`

---

## The only two config files

| Scope | File | What to edit |
|-------|------|--------------|
| **Local** | `local/.env` | `WEAVIATE_API_KEY` (copy from `local/.env.example`) |
| **Azure** | `terraform/terraform.tfvars` | everything Azure — region, sizes, rate limits, emails, budget |

Do not scatter config anywhere else.

### Placeholders you MUST change before deploying to Azure
In `terraform/terraform.tfvars`:
- `apim_publisher_email` — `you@example.com` → a real address
- `budget_contact_emails` — `["you@example.com"]` → real address(es)
- `budget_start_date` — must be the first of a month, RFC3339 (e.g. `2026-08-01T00:00:00Z`)
- Review `prefix`, `location`, VM/disk sizes, and `apim_sku` for cost.

---

## Local quickstart

```bash
cp local/.env.example local/.env      # single place for local config
make local-up                         # build + run Weaviate + MCP, auto-create schema, seed
make verify                           # smoke test the security checks on both surfaces
make local-down                       # stop + delete the volume
```

`make verify` must show `/health` → `ok`, then `PASS` for every check on **both**
the REST and MCP surfaces:
- public search → returns the **public** doc only, even with a spoofed group header
- retrieval as `Finance` → returns the **Finance** doc
- retrieval as `Finance` aimed at Legal's content → **never** leaks Legal
- retrieval with **no** groups → returns **empty** (fail-closed)

> **Local vs cloud auth.** Locally there is no APIM, so you set `X-Auth-Groups`
> yourself to simulate the claim APIM would inject from a validated JWT. In
> Azure, APIM validates the token and injects that header; the MCP service never
> sees a raw token. Set `ENFORCE_LOCAL_INGEST_ROLE=true` in `local/.env`-driven
> compose env to also simulate the `Ingest.Write` role gate locally.

---

## Groups: names vs Entra object IDs (`GROUP_MAP`)

Documents are tagged with readable group **names** (`securityGroups: ["Finance"]`),
but Entra's `groups` claim carries group **object IDs** (GUIDs) — that's what APIM
puts in `X-Auth-Groups`. `GROUP_MAP` bridges the two:

```
GROUP_MAP="8f4a1c2e-...=Finance,9b2c3d4e-...=Legal"
```

- **Unset (local):** the header is taken at face value, so you can send `Finance`.
- **Set (Azure, wired by terraform):** only listed object IDs are honored and are
  translated to names. Anything else is **dropped, not trusted** — so a caller who
  reaches the Container App directly and sends `X-Auth-Groups: Finance` gets nothing.

Without a correct map in cloud, GUIDs are compared against names, match nothing, and
**every authorized user silently gets zero results** (fail-closed, but broken).
Terraform creates one Entra security group per `security_groups` entry in
`terraform.tfvars` and generates the map automatically. To rehearse the cloud
behaviour locally, set `GROUP_MAP` in your environment before `make local-up`.

---

## Embeddings

The MCP tools take text, so the service embeds it. Configured by env
(`local/.env` locally, terraform in Azure):

| Var | Values | Notes |
|---|---|---|
| `EMBEDDING_PROVIDER` | `fake` (local default), `jina` | `fake` is deterministic and offline |
| `EMBEDDING_DIM` | `1024` (default) | must match the model **and** existing data |
| `JINA_API_KEY` | — | required only for `jina` |

> **`fake` is a plumbing stand-in, not a semantic embedder** — dimension-correct and
> deterministic so the stack and tests run with no key and no network, but similar text
> is *not* nearby in its space. Use `jina` for real retrieval quality.
>
> **A Weaviate collection has one vector dimensionality.** Changing `EMBEDDING_DIM` (or
> switching to a model with a different width) against an existing volume fails with
> `vector lengths don't match`. Run `make local-down` (deletes the volume) and re-seed.

---

## Test suite (local ↔ prod via one config file)

`tests/config.yaml` is the **single switch** between testing the local stack and
a deployed Azure environment — flip `active: local` / `active: prod` and nothing
else in `tests/` needs to change.

```bash
cp tests/config.yaml.example tests/config.yaml   # first time only; gitignored (may hold real tokens)
make test                                        # installs tests/requirements.txt, runs pytest
```

- **`active: local`** (default): tests set `X-Auth-Groups` directly, same as
  `make verify`, since there's no APIM locally to derive it from a token.
- **`active: prod`**: tests present real Entra bearer tokens instead
  (`bearer_token_finance`, `bearer_token_legal`, `bearer_token_no_groups`,
  `bearer_token_ingest`) — fill these in and set `base_url` to
  `terraform output -raw apim_gateway_url`. Any test whose required token is
  blank **skips** with a clear reason rather than failing.

Covers, on **both** the REST and MCP surfaces: `/public` returns public-only (and
ignores a spoofed auth header), retrieval returns the right department's doc,
cross-group isolation (a Finance-scoped query aimed at Legal's own content never
leaks Legal), and the no-groups fail-closed case. Plus: health, an ingest →
retrieve round trip, that `/ingest` rejects a wrong-length vector instead of
reporting success, that MCP tools are discoverable and don't expose the injected
`ctx` in their schema, and the `GROUP_MAP` resolution rules.

`tests/test_auth.py` runs in-process rather than against the container — it's the
only place the **cloud** group path can be covered, since local mode has no APIM
and therefore never sees the Entra GUIDs a real token carries.

---

## Azure deploy (human runs these — never auto-run)

```bash
az login
# 1. Review and edit terraform/terraform.tfvars (see placeholders above)
make plan                 # terraform init + plan — safe, creates nothing
make deploy               # terraform apply -auto-approve — creates everything
```

- **APIM takes ~30–45 minutes** to provision — this dominates deploy time.
- `make deploy` also builds and pushes the MCP image into ACR via `az acr build`
  (uses your logged-in `az` session), then deploys the Container App.

### Manual post-deploy steps
Terraform creates the groups and the role but deliberately does **not** decide who
holds them — membership is an Entra operation, not something this service exposes.

1. **Put users in the security groups.** Terraform creates `${prefix}-Finance` and
   `${prefix}-Legal` (from `security_groups` in `terraform.tfvars`). Add users in the
   Entra portal → **Groups**, or via Microsoft Graph / `azuread_group_member`. A user
   in no group retrieves nothing. Confirm the wiring with:
   ```bash
   cd terraform && terraform output security_group_ids   # name => object ID
   ```
2. **Assign the `Ingest.Write` app role.** In the Entra portal → **Enterprise
   applications** → `${prefix}-api` → **Users and groups**, assign `Ingest.Write` to
   the users or service principals allowed to ingest (or do it via Microsoft Graph).
3. **Retrieve secrets when needed:**
   ```bash
   cd terraform
   terraform output -raw weaviate_api_key      # Weaviate API key
   terraform output -raw vm_ssh_private_key     # SSH key for the Weaviate VM
   ```

### Teardown
```bash
make destroy              # terraform destroy -auto-approve
```

---

## Dev vs prod: `private_networking`

`terraform.tfvars` → `private_networking`:

- **`false` (default, dev/test):** APIM `Developer_1` + MCP externally reachable,
  so a single `terraform apply` works out of the box. **Weaviate stays private**
  in both profiles.
- **`true` (prod):** internal-only MCP. **Requires `apim_sku = "Premium_1"`** so
  APIM can VNet-inject and reach the internal MCP. Also consider enabling
  `enable_kv_private_endpoint` and Front Door Premium (managed WAF) in front of
  the public endpoint.

---

## Cost (indicative — verify in INR for your region)

| Layer | Dev/test default | Prod (`private_networking=true`) |
|---|---|---|
| API Management | Developer ~$50/mo | Premium ~$2,800+/mo |
| Weaviate VM + disk | B2s + P6 ~$40/mo | D2s/D4s_v5 + P10 ~$90–160/mo |
| MCP (Container Apps) | ~$0–20/mo | ~$30–120/mo |
| Front Door (optional) | off | Standard ~$35/mo |
| Key Vault PE (optional) | off | ~$8/mo |
| Log Analytics / KV / ACR | ~$5–25/mo | ~$25–100/mo |
| **Rough total** | **~$100–150/mo** | **~$3,000–3,300/mo** |

Inline `💰` comments in `terraform.tfvars` mark each cost driver. The
`azurerm_consumption_budget_resource_group` in `budget.tf` emails
`budget_contact_emails` at 80% and 100% of `budget_amount` — set both before deploying.

---

## Layout

```
mcp-weaviate/
├── Makefile                 # local-up / local-down / verify | init / plan / deploy / destroy
├── local/                   # docker-compose local stack + .env (single local config)
├── mcp/                     # the service (Dockerfile, app/)
│   └── app/  main.py        # FastAPI: REST endpoints + mounts the MCP app at /mcp
│              mcp_server.py # MCP tools (search_documents, search_public_documents)
│              auth.py       # X-Auth-Groups -> group names (GROUP_MAP); shared by both
│              embedding.py  # jina | fake providers
└── terraform/               # Azure IaC; terraform.tfvars = single Azure config
```
