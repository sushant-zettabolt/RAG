# Secure MCP + Weaviate on Azure

An **MCP service** wraps a self-hosted **Weaviate** vector database and serves
access-controlled document chunks through three endpoints:

| Endpoint    | Auth                                | Purpose                          | Rate limit             |
|-------------|-------------------------------------|----------------------------------|------------------------|
| `/retrieve` | **Authenticated** (Entra JWT)       | RBAC-filtered chunk retrieval    | per user (default 100) |
| `/ingest`   | **Authenticated + `Ingest.Write`**  | Add docs/vectors/metadata        | per user (default 20)  |
| `/public`   | **Unauthenticated**                 | Public-only chunks for anonymous | per IP, stricter (10)  |

Security is layered: **authentication** at the edge (Entra ID + APIM),
**authorization context** extracted from the token by APIM, and the
**MCP service as a pure Weaviate wrapper** that turns that context into a
Weaviate `where` filter. Unauthorized chunks are never returned — the filter is
enforced *inside* Weaviate. `/public` and `/retrieve` both **fail closed**.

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
make verify                           # smoke test the four security checks
make local-down                       # stop + delete the volume
```

`make verify` must show:
- `/health` → `ok`
- `/public` → returns the **public** doc only
- `/retrieve` with `X-Auth-Groups: Finance` → returns the **Finance** doc
- `/retrieve` with **no** groups → returns **empty** (fail-closed)

> **Local vs cloud auth.** Locally there is no APIM, so you set `X-Auth-Groups`
> yourself to simulate the claim APIM would inject from a validated JWT. In
> Azure, APIM validates the token and injects that header; the MCP service never
> sees a raw token. Set `ENFORCE_LOCAL_INGEST_ROLE=true` in `local/.env`-driven
> compose env to also simulate the `Ingest.Write` role gate locally.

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

Covers: health, `/public` returns public-only (and ignores a spoofed auth
header), `/retrieve` returns the right department's doc, cross-group isolation
(a Finance-scoped query at Legal's vector never leaks Legal), the no-groups
fail-closed case, and an ingest → retrieve round trip (local only).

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

### Two manual post-deploy steps
1. **Assign the `Ingest.Write` app role.** Terraform *creates* the role but does
   not decide who holds it. In the Entra portal → **Enterprise applications** →
   `${prefix}-api` → **Users and groups**, assign `Ingest.Write` to the users or
   service principals allowed to ingest (or do it via Microsoft Graph).
2. **Retrieve secrets when needed:**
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
├── mcp/                     # FastAPI MCP service (Dockerfile, app/)
└── terraform/               # Azure IaC; terraform.tfvars = single Azure config
```
