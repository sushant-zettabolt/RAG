# Secure MCP + Weaviate on Azure

A service wrapping a self-hosted **Weaviate** vector database, serving
access-controlled document chunks. **Reading is MCP-only** (Model Context Protocol,
Streamable HTTP); writing and health are REST.

**MCP** — **one mount per security group, plus a public one.** Each mount is its own
single-tool MCP server, so the group being addressed lives in the **URL** — the one
thing an API gateway can gate on. That is what lets APIM answer a real `401`/`403`
*before* the request reaches Python. See `DESIGN-per-group-tools.md`.

| Mount            | Tool          | Auth                                | Returns                                                        |
|------------------|---------------|-------------------------------------|----------------------------------------------------------------|
| `/mcp/public/`   | `public`      | none                                | public chunks (`isPublic == true`) only                        |
| `/mcp/UG1/`      | `UG1`         | Bearer token, **member of `UG1`**   | chunks tagged `UG1` · non-member → **403** · no token → **401** |
| `/mcp/UG2..UG4/` | `UG2`…`UG4`   | same, each enforcing **its own** group | mirrors `UG1`                                               |

`UG1`…`UG4` come from one list — `security_groups` in `terraform.tfvars` — which also
generates the Entra security groups, the APIM operations + their 401/403 policies, and
the container mounts. Add a name there and the whole surface expands from it. Rate limits
differ by mount: a valid group token is counted **per user** (default 100/min); the
public mount is **per IP** on a stricter number (default 10/min) plus a daily quota.

Each group tool also **re-checks membership and fails closed to empty** — defence for a
caller who reaches the container directly inside the VNet (bypassing APIM), and the only
enforcement locally, where there is no APIM. See `DESIGN-per-group-tools.md` §7.2/§7.4.

> **Login has three modes**, same code, chosen by which of `entra_dcr_shim_enabled` /
> `workos_issuer` is set (never both — a Terraform precondition rejects it):
> - **Entra DCR shim — the deployed, live-verified path.** Set
>   `entra_dcr_shim_enabled = true`. A self-hosted authorization server (`entra-shim/`)
>   implements RFC 7591 dynamic client registration — which Entra does not offer — and
>   federates straight to Entra ID. The MCP client discovers the login, the user does
>   browser SSO **once**, and refresh is silent. No token pasting, no third-party IdP,
>   and real per-device revocation. See `DESIGN-oauth-entra-dcr-shim.md`,
>   `IDENTITY-AND-ONBOARDING.md`, and `DEPLOY-AND-TEST.md` Path C.
> - **Entra bearer (default, `entra_dcr_shim_enabled = false`):** you mint a token by hand
>   (`az account get-access-token`) and pass it as `Authorization: Bearer …`. APIM
>   validates it against Entra. Fine for smoke tests; tokens expire in ~60–90 min.
> - **WorkOS AuthKit (superseded):** set `workos_issuer` for the same OAuth shape via a
>   third-party IdP. Kept intact as a fallback but never deploy-verified — the shim
>   replaced it. See `DESIGN-oauth-workos.md`, `WORKOS-SETUP.md`.
>
> **Under the shim, access comes from Entra *App Roles*, not group membership** — adding
> someone to `mcpwv-UG1` grants nothing and fails silently. See `IDENTITY-AND-ONBOARDING.md`.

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
the real MCP protocol client against the per-group mounts (`/mcp/UG1/`…, `/mcp/public/`):
- `/retrieve` and `/public` are **gone** (404) — retrieval has no REST path
- the `/mcp/UG1/` mount, as a `UG1` member → returns the **UG1** doc
- the `UG1` tool aimed at another group's content → **never** leaks it
- `/mcp/UG1/` with `X-Auth-Groups: UG2` (wrong group) → **fails closed to empty**
- `/mcp/public/` → public chunks only, even with a spoofed group header
- a mismatched `params.name` on a mount → unknown-tool error, not another group's data

> **Local vs cloud auth.** Locally there is no APIM, so you set `X-Auth-Groups`
> yourself to simulate the claim APIM would inject from a validated JWT. In
> Azure, APIM validates the token and injects that header; the MCP service never
> sees a raw token. Set `ENFORCE_LOCAL_INGEST_ROLE=true` in `local/.env`-driven
> compose env to also simulate the `Ingest.Write` role gate locally.

---

## Groups: names vs Entra object IDs (`GROUP_MAP`)

Documents are tagged with readable group **names** (`securityGroups: ["UG1"]`),
but an Entra `groups` claim carries group **object IDs** (GUIDs) — that's what APIM
puts in `X-Auth-Groups`. `GROUP_MAP` bridges the two:

```
GROUP_MAP="8f4a1c2e-...=UG1,9b2c3d4e-...=UG2"
```

- **Unset (local):** the header is taken at face value, so you can send `UG1`.
- **Set (Azure Entra path, wired by terraform):** only listed object IDs are honored and
  are translated to names. Anything else is **dropped, not trusted** — so a caller who
  reaches the Container App directly and sends `X-Auth-Groups: UG1` gets nothing.

Without a correct map on the Entra path, GUIDs are compared against names, match nothing,
and **every authorized user silently gets zero results** (fail-closed, but broken).
Terraform creates one Entra security group per `security_groups` entry and generates the
map automatically. To rehearse it locally, set `GROUP_MAP` before `make local-up`.

> **The shim and WorkOS paths both clear `GROUP_MAP` — and neither uses groups at all.**
> Both carry group **names** (`UG1`), not GUIDs: WorkOS via role slugs, the shim via Entra
> **App Role** values in its introspection response. With a GUID→name map still set,
> `resolve_groups` would treat a name as an unmapped key and **drop it → every search
> returns `[]`**. So when either is enabled, terraform sets `GROUP_MAP=""` (names pass
> through) — `mcp.tf`, `local.oauth_enabled || local.shim_enabled`.
>
> Consequence under the shim: the `mcpwv-UG1…UG4` security groups above are **inert**.
> Nothing reads the `groups` claim; authorization is entirely App-Role-driven. The GUID
> map matters only on the plain Entra-bearer path. See `IDENTITY-AND-ONBOARDING.md` §1
> and `DESIGN-oauth-workos.md` §6.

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
  (`bearer_token_ug1`…`bearer_token_ug4`, `bearer_token_no_groups`,
  `bearer_token_ingest`) — fill these in and set `base_url` to
  `terraform output -raw apim_gateway_url`. Any test whose required token is
  blank **skips** with a clear reason rather than failing.

> **`active: prod` targets the Entra-bearer path (Path A).** It expects tokens you can
> paste. On the shim path those tokens are **opaque and browser-minted**, so there is
> nothing to paste — verification there is the live walkthrough in `DEPLOY-AND-TEST.md`
> Path C (401 → SSO → consent → 200, and the negative 403 case), not this suite.

Covers the MCP surface (the whole read path): the right group's doc comes back on its
own mount, cross-group isolation (a `UG1` query aimed at another group's content never
leaks it, and a mismatched `params.name` finds no handler), the `public` tool ignoring a
spoofed auth header, and the wrong-group mount failing closed to empty. Plus: health, that
`/retrieve` and `/public` stay **404** (retrieval must not regrow a REST path), an
ingest → MCP-search round trip, that `/ingest` rejects a wrong-length vector instead of
reporting success, that `k` is bounded in the schema and out-of-range values are rejected,
that tools don't expose the injected `ctx`, and the `GROUP_MAP` resolution rules.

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
Terraform creates the roles and groups but deliberately does **not** decide who holds
them — that's an Entra operation, not something this service exposes.

Full procedure, every way to do it, and the offboarding half:
**`IDENTITY-AND-ONBOARDING.md`**. The short version:

1. **Assign each user a group App Role** (`UG1`…`UG4`) on the `${prefix}-api` app:
   Entra portal → **Enterprise applications** → `${prefix}-api` → **Users and groups** →
   Add → pick the user → **Select a role**. Or in bulk from a roster CSV with
   `entra-shim/scripts/assign_role.py`. A user with no role retrieves nothing.

   > ⚠️ **Under the shim (`entra_dcr_shim_enabled = true`), do NOT use the security
   > groups for this.** Adding someone to `${prefix}-UG1` grants nothing and fails
   > *silently* — they sign in fine and get a 403. Only App Role assignment works.
   > The `security_group_ids` output applies to the plain Entra-bearer path only.

2. **Assign the `Ingest.Write` app role** the same way, to whoever may ingest — it is a
   separate assignment from the group roles, needed for seeding (`DEPLOY-AND-TEST.md`
   Path C step 7).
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
│   └── app/  main.py        # mounts /mcp/<group>/ + /mcp/public/, serves REST /ingest + /health
│              mcp_server.py # build_servers(): one single-tool MCP server per group + public
│              auth.py       # X-Auth-Groups -> group names (GROUP_MAP)
│              topics.py     # ONE source for seeded chunks AND tool descriptions
│              embedding.py  # jina | fake providers, startup validation
├── entra-shim/              # the self-hosted OAuth authorization server (Path C)
│   ├── app/  main.py        # /register /authorize /callback /consent /token /introspect /admin
│   │          pkce.py tokens.py crypto.py rotation.py redirect_uri.py   # security primitives
│   │          entra_client.py db.py                # upstream Entra leg; device registry
│   ├── scripts/             # assign_role.py (roster -> App Roles), revoke_user.py
│   └── tests/               # 72 tests: PKCE, envelope crypto, refresh rotation, e2e
└── terraform/               # Azure IaC; terraform.tfvars = single Azure config
                             # entra_shim.tf + pol-group-entra-shim = the shim (Path C)
                             # oauth.tf   + pol-group-workos      = WorkOS, superseded
```

## Docs

| File | What it covers |
|---|---|
| `IDENTITY-AND-ONBOARDING.md` | Creating users, granting access, what stores what, every token in the flow |
| `DEPLOY-AND-TEST.md` | Step-by-step deploy + test for all three paths, plus the live-hit gotchas table |
| `DESIGN-oauth-entra-dcr-shim.md` | Why the shim exists and how it's built |
| `DESIGN-per-group-tools.md` | Why the group lives in the URL path |
| `ARCHITECTURE.md` | Azure resource topology, request paths, findings |
| `LEARNING-MAP.md` | What this project teaches, and what it deliberately doesn't |
| `DESIGN-oauth-workos.md`, `WORKOS-SETUP.md` | The superseded WorkOS path, kept as a fallback |
