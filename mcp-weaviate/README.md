# Secure MCP + Weaviate on Azure

A service wrapping a self-hosted **Weaviate** vector database, serving
access-controlled document chunks. **Reading is MCP-only** (Model Context Protocol,
Streamable HTTP): all retrieval goes through a single `/mcp/` endpoint, so the RBAC
filter lives in exactly one place. Writing and health are REST.

**MCP** — one endpoint, `/mcp/`. Takes text and embeds it for you, so an MCP client
(Claude Desktop, an agent) can point straight at it. **Auth is optional on this
endpoint** — a bearer token gets you role-based results, no token gets you public
ones:

| Tool                      | With a token (authenticated)              | With no token (anonymous)      |
|---------------------------|-------------------------------------------|--------------------------------|
| `search_documents`        | chunks in the caller's security groups    | **empty** (fails closed)       |
| `search_public_documents` | public chunks                             | public chunks                  |

Both tools are visible to every caller; the difference is entirely in what they
return. `search_documents` reads the caller's groups and **fails closed to empty**
when there are none; `search_public_documents` takes no auth context and can only
ever return `isPublic == true` rows. Rate limits differ by caller: authenticated
requests are counted **per user** (default 100/min), anonymous ones **per IP** on a
stricter number (default 10/min) plus a daily quota.

> **One endpoint, so the anonymous caller *sees* `search_documents`** (and may call
> it — it just returns nothing). An earlier design used a second, separate MCP server
> that didn't carry the tool at all; this is simpler, at the cost of that extra layer.
> The guarantee now rests entirely on the fail-closed check, so that check is load-bearing.

**REST** — everything that isn't retrieval:

| Endpoint  | Auth                               | Purpose                       | Rate limit            |
|-----------|------------------------------------|-------------------------------|-----------------------|
| `/ingest` | **Authenticated + `Ingest.Write`** | Add docs/vectors/metadata     | per user (default 20) |
| `/health` | internal probe                     | liveness (not routed by APIM) | —                     |

Ingested vectors must come from the same model and width the MCP tools query with
(`EMBEDDING_*`), or retrieval returns noise. `/ingest` enforces the width; matching
the *model* is the caller's responsibility.

Security is layered: **authentication** at the edge (Entra ID + APIM),
**authorization context** extracted from the token by APIM, and the
**service as a pure Weaviate wrapper** that turns that context into a
Weaviate `where` filter. Unauthorized chunks are never returned — the filter is
enforced *inside* Weaviate. Every retrieval path **fails closed**: no
authorization context means no results, never all results. In Azure the Container
App accepts traffic **only from APIM's IP**, so the token check can't be skipped by
calling the container directly.

See `../mcp-vectordb-architecture.md` for the full design rationale.

---

## Prerequisites

- **Local:** `docker` + `docker compose`, `make`, `curl`
- **Azure (human, manual):** `terraform >= 1.6`, `az` CLI (logged in via `az login`), `make`

---

## The only two config files

| Scope | File | What to edit |
|-------|------|--------------|
| **Local** | `local/.env` | `WEAVIATE_API_KEY`, embedding vars (copy from `local/.env.example`) |
| **Azure** | `terraform/terraform.tfvars` | everything Azure — region, sizes, rate limits, emails, budget |

Do not scatter config anywhere else. The **one** exception is secrets, which must
never enter a committed file: `local/.env` is gitignored, and the Jina key reaches
Azure via `export TF_VAR_jina_api_key=...` → Key Vault (see **Embeddings**).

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
make verify                           # smoke test the security checks on the /mcp/ endpoint
make local-down                       # stop + delete the volume
```

`make verify` must show `/health` → `ok`, then `PASS` for every check, which drive
the real MCP protocol client against the single `/mcp/` endpoint:
- `/retrieve` and `/public` are **gone** (404) — retrieval has no REST path
- authenticated as `Finance` → returns the **Finance** doc
- authenticated as `Finance` aimed at Legal's content → **never** leaks Legal
- `search_public_documents` → public only, even with a spoofed group header
- anonymous (no token) `search_public_documents` → public chunks
- anonymous `search_documents` → **empty** (fails closed)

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
(`local/.env` locally; `terraform.tfvars` → container env in Azure):

| Var | Values | Notes |
|---|---|---|
| `EMBEDDING_PROVIDER` | `fake` (local default), `jina` (Azure default) | `fake` is deterministic and offline |
| `EMBEDDING_MODEL` | `jina-embeddings-v3` | ignored by `fake` |
| `EMBEDDING_DIM` | `1024` (default) | must match the model **and** existing data |
| `JINA_API_KEY` | — | required only for `jina` |

The service **refuses to start** if the config can't embed (`jina` with no key, an
unknown provider, a non-numeric dim) — a missing key must fail the boot, not the
first search, or a broken revision goes live looking healthy.

In Azure the key comes from Key Vault. It is **not** in `terraform.tfvars` — that
file is committed. Export it instead, and terraform stores it as a secret:

```bash
export TF_VAR_jina_api_key='jina_...'
make deploy
```

`terraform plan` fails fast if `embedding_provider = "jina"` and no key is set.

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

Covers the MCP surface (the whole read path): the right department's doc comes back,
cross-group isolation (a Finance-scoped query aimed at Legal's own content never
leaks Legal), `search_public_documents` ignoring a spoofed auth header, and the two
anonymous cases on the shared endpoint — `search_public_documents` still works, while
`search_documents` fails closed to empty. Plus: health, that `/retrieve` and
`/public` stay **404** (retrieval must not regrow a REST path), an ingest → MCP-search
round trip, that `/ingest` rejects a wrong-length vector instead of reporting success,
that `k` is bounded in the schema and out-of-range values are rejected, that tools
don't expose the injected `ctx`, and the `GROUP_MAP` resolution rules.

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

- **`false` (default, dev/test):** APIM `Developer_1`; the Container App has public
  ingress but is **IP-restricted to APIM's gateway IP**, so APIM is still the only
  way in and the JWT check can't be bypassed. **Weaviate stays private** in both
  profiles. A single `terraform apply` works out of the box.
- **`true` (prod):** internal-only MCP — the ingress isn't public at all, so no IP
  allow-list is needed. **Requires `apim_sku = "Premium_1"`** so APIM can VNet-inject
  and reach the internal MCP. Also consider enabling `enable_kv_private_endpoint` and
  Front Door Premium (managed WAF) in front of the public endpoint.

> The IP allow-list makes `false` a defensible dev/test posture rather than an open
> door, but it is a firewall rule, not a network boundary: it depends on APIM's public
> IP staying stable, and it's rebuilt if that IP changes. `true` is still the prod
> answer — the trade is purely cost (see below).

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

### Those monthly figures are for something left running

Azure bills APIM **hourly** and most else **per second**, so the `/mo` numbers are
`hourly-rate × 730`. A short test costs a slice of that, not the whole month:

| SKU | Monthly | ≈ Hourly | A ~1-hour test |
|---|---|---|---|
| APIM `Developer_1` | ~$50 | ~$0.07 | a few cents |
| APIM `Premium_1` | ~$2,800 | ~$3.85 | a few dollars |

So **spinning up for an hour and running `make destroy` is cheap** — you do *not* pay
$2,800 to try it. Three caveats:

1. **You must actually tear down.** Billing stops at `make destroy`, not when you stop
   using it. Leaving it up is what costs the monthly figure.
2. **APIM takes 30–45+ min to provision** (Premium longer), so most of a 1-hour window
   is the gateway coming up. Budget for that, or the test outlives the hour.
3. **You probably don't need Premium to test.** Premium is only for
   `private_networking = true` (VNet injection). A functional end-to-end test runs on
   `Developer_1` + `private_networking = false` — the current defaults — for cents.

**Local costs nothing.** `make local-up` is Docker only; the sole external charge is
Jina embedding tokens (fractions of a cent). Validate everything locally first, then
use Azure only to check the APIM/Entra wiring.

---

## Layout

```
mcp-weaviate/
├── Makefile                 # local-up / local-down / verify | init / plan / deploy / destroy
├── local/                   # docker-compose local stack + .env (single local config)
├── mcp/                     # the service (Dockerfile, app/)
│   └── app/  main.py        # mounts /mcp, serves REST /ingest + /health
│              mcp_server.py # the MCP server and its two tools
│              auth.py       # X-Auth-Groups -> group names (GROUP_MAP)
│              embedding.py  # jina | fake providers, startup validation
└── terraform/               # Azure IaC; terraform.tfvars = single Azure config
```
