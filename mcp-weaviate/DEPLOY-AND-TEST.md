# Deploy & Test — MCP Weaviate (per-group RBAC + WorkOS OAuth)

Self-contained runbook. Branch `feat/mcp-oauth-entra-bridge`.

## Where things stand
- **Per-group RBAC** (`feat/per-group-tool-rbac`, merged into this branch): one MCP mount +
  single tool per security group (`/mcp/UG1/`…`/mcp/UG4/`) plus `/mcp/public/`. APIM
  enforces 401/403 per group. 31 local tests + verify.py pass.
- **WorkOS OAuth** (this branch, Phase 1+2): real browser-SSO login via WorkOS AuthKit
  (federates SSO+SCIM to Entra), gated behind `var.workos_issuer`. `terraform validate`
  passes with OAuth off and on. **Not deploy-verified yet** (no local APIM).
- Related docs: `DESIGN-per-group-tools.md`, `DESIGN-oauth-workos.md`, `WORKOS-SETUP.md`,
  `ARCHITECTURE.md`.

Two deploy modes, same code, chosen by whether `workos_issuer` is set:
- **Path A** — deploy now, manual Entra bearer tokens (no WorkOS).
- **Path B** — real WorkOS SSO login (needs `WORKOS-SETUP.md` done first).

---

## Ready to deploy? (checked 2026-07-20)

**Path A (Entra bearer tokens): yes**, after the two edits below. `terraform validate` passes
with OAuth off *and* on, the local stack passes `make verify` (per-group 401/403 isolation),
and a deploy with `workos_issuer` empty is byte-identical to the pre-OAuth stack.

Edit `terraform/terraform.tfvars` first — these are still placeholders:
- [ ] `apim_publisher_email` — `you@example.com` → a real address (APIM **requires** it)
- [ ] `budget_contact_emails` — `["you@example.com"]` → real address(es), or budget alerts go nowhere
- [ ] confirm `budget_start_date` is the first of a month, RFC3339

**Path B (WorkOS SSO): not yet.** Do `WORKOS-SETUP.md` (WorkOS tenant + Entra SSO **+ SCIM**
+ the `groups` claim) and send back a decoded staging token so the claim wiring is confirmed.
Until then, leave `workos_issuer` empty and deploy Path A.

> Security reminder: the Jina key goes in via `export TF_VAR_jina_api_key=…` only — never in
> `terraform.tfvars` (committed). The current key has been in chat history; **rotate it** before
> a real deploy.

---

## Prerequisites (both paths)
```bash
az login                              # run interactively:  ! az login
export TF_VAR_jina_api_key='jina_...' # REQUIRED; never in terraform.tfvars (it's committed)
cd /root/mcp-rag/mcp-weaviate
```
> ⚠️ First `make deploy` provisions APIM Developer — **~30–45 min**, ~$50/mo (budget alert
> wired). Not a fast loop. `make plan` is free/instant — always eyeball it first.

---

## Path A — deploy now, no WorkOS (Entra bearer tokens)
`workos_issuer` stays empty (default) → no OAuth resources, per-group RBAC with tokens.

```bash
make plan       # expect: 16 APIM ops, 5 mounts, GROUP_MAP set, NO oauth resources
make deploy     # terraform apply -auto-approve (~30-45 min first time) — YOU run this
```
Identity + token:
```bash
terraform -chdir=terraform output security_group_ids   # -> assign your user to mcpwv-UG1 in Entra
API=$(terraform -chdir=terraform output -raw api_app_id)
APIM=$(terraform -chdir=terraform output -raw apim_gateway_url)
az account get-access-token --resource "api://$API" --query accessToken -o tsv
# paste the token into https://jwt.ms and confirm it has a `groups` claim with UG1's object id
```
Register + test in Claude Code:
```bash
claude mcp add --transport http ug1 "$APIM/mcp/UG1/" --header "Authorization: Bearer <token>"
claude mcp add --transport http pub "$APIM/mcp/public/"
claude mcp list        # expect ✓ Connected
```
| Call | Expect |
|---|---|
| `UG1` tool, member of UG1 | **200** (results, or `[]` until UG1 docs ingested — see Data note) |
| `UG1` tool, member of UG2 only | **403** at APIM |
| `UG1` tool, no/expired token | **401** at APIM |
| `public` tool, no token | **200** public docs |

Caveat: bearer tokens expire ~60–90 min; re-mint and re-add. This is the "manual" flow
WorkOS (Path B) replaces.

---

## Path B — real WorkOS SSO login
1. **Do `WORKOS-SETUP.md` first** — WorkOS staging tenant + Entra **SSO + SCIM** + a
   `groups` claim (array of `security_groups` names like `["UG1"]`) + enable DCR. Paste a
   decoded token to confirm the claim shape before deploying.
2. Add to `terraform/terraform.tfvars`:
   ```hcl
   workos_issuer      = "https://<tenant>.authkit.app"
   workos_audience    = "<your MCP resource audience>"
   oauth_groups_claim = "groups"
   ```
3. Deploy:
   ```bash
   make plan     # now: /.well-known/oauth-protected-resource + pol-group-workos + GROUP_MAP cleared
   make deploy
   ```
4. Register with **no header** — Claude discovers the login:
   ```bash
   APIM=$(terraform -chdir=terraform output -raw apim_gateway_url)
   claude mcp add --transport http ug1 "$APIM/mcp/UG1/"
   ```
| Step | Expect |
|---|---|
| first use after add | 401 → Claude fetches metadata → **opens browser → WorkOS → Entra SSO (once)** |
| after login | tokens stored; **subsequent use needs no login** (silent refresh) |
| UG1 user → `UG1` / `UG2` | **200** / **403** |
| `claude mcp list` | ✓ Connected, no header configured |

If the deployed token's group claim isn't `groups: ["UG1"]` (e.g. GUIDs or `mcpwv-UG1`):
one-line fix — set `oauth_groups_claim`, and if values are GUIDs keep `GROUP_MAP` instead
of clearing it (`DESIGN-oauth-workos.md` §6). Send me the decoded token.

---

## Data note — seed the cloud with the demo docs (so 200s aren't empty)
Cloud Weaviate starts empty. `seed.py` can now seed cloud too: it embeds the
Finance/Legal/Engineering/SecOps sample chunks from `topics.py` and POSTs them through APIM.
It needs a bearer token with the **`Ingest.Write`** app role (README post-deploy step 2) and
the local stack running — the local container does the embedding, so keep
`EMBEDDING_PROVIDER=jina` + `JINA_API_KEY` in `local/.env` to match cloud's model + width.

```bash
APIM=$(terraform -chdir=terraform output -raw apim_gateway_url)
API=$(terraform -chdir=terraform output -raw api_app_id)
INGEST=$(az account get-access-token --resource "api://$API" --query accessToken -o tsv)
#   ^ the calling principal must be assigned Ingest.Write on the mcpwv-api app

docker compose -f local/docker-compose.yml exec -T \
  -e MCP_URL="$APIM" -e INGEST_TOKEN="$INGEST" mcp python seed.py
# -> seed: 200 {'ingested': 14}
```
Now a `UG1` member asking *"how much revenue last quarter?"* gets the Q2 earnings chunk, and
Claude picks the tool from its description — no "use the UG1 tool" needed.

> You do **not** need data to validate RBAC — the **401 vs 403 vs 200** distinction is the
> test and works on an empty DB. Seed only when you want the tools to return real content.

## Local sanity (no Azure)
```bash
make local-up && make verify && make test   # 31 tests; per-group mounts on localhost:8090
make local-down
```

## Teardown (stops the meter)
```bash
make destroy
```
