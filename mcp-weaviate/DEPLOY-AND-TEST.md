# Deploy & Test — MCP Weaviate (per-group RBAC + WorkOS OAuth + Entra DCR shim)

Self-contained runbook. Branch `feat/mcp-oauth-entra-bridge`.

## Where things stand
- **Per-group RBAC** (`feat/per-group-tool-rbac`, merged into this branch): one MCP mount +
  single tool per security group (`/mcp/UG1/`…`/mcp/UG4/`) plus `/mcp/public/`. APIM
  enforces 401/403 per group. 31 local tests + verify.py pass.
- **WorkOS OAuth** (this branch, Phase 1+2): real browser-SSO login via WorkOS AuthKit
  (federates SSO+SCIM to Entra), gated behind `var.workos_issuer`. `terraform validate`
  passes with OAuth off and on. **Not deploy-verified yet** (no local APIM). Real DCR+PKCE
  login against WorkOS was never exercised — see `DESIGN-oauth-entra-dcr-shim.md` §1 for why
  Path C below exists.
- **Entra DCR shim** (this branch, commits `c08dd8e` → `09d4d6f`): self-hosted replacement
  for WorkOS — an `entra-shim/` FastAPI service implements DCR itself and federates
  directly to Entra ID, gated behind `var.entra_dcr_shim_enabled` (mutually exclusive with
  `workos_issuer`). 72 pytest tests pass (PKCE, opaque tokens, envelope encryption, refresh
  rotation + reuse detection, a full mocked end-to-end flow).
  ✅ **DEPLOY-VERIFIED against a real tenant, 2026-07-22.** Full chain proven live: DCR →
  browser SSO → shim consent → opaque token → per-request introspection → per-group 403 →
  filtered retrieval, with 29 seeded chunks and **zero cross-group leakage**. Nine
  deploy-only failure modes were found and fixed along the way — the gotchas table below.
  **This is the path the live stack runs.**
- Related docs: `IDENTITY-AND-ONBOARDING.md` (user onboarding, tokens, revocation),
  `DESIGN-oauth-entra-dcr-shim.md`, `DESIGN-per-group-tools.md`, `ARCHITECTURE.md` §7,
  `DESIGN-oauth-workos.md` + `WORKOS-SETUP.md` (superseded).

Three deploy modes, same code, chosen by which of `workos_issuer` / `entra_dcr_shim_enabled`
is set (never both):
- **Path A** — deploy now, manual Entra bearer tokens (no WorkOS, no shim).
- **Path B** — real WorkOS SSO login (needs `WORKOS-SETUP.md` done first).
- **Path C** — real Entra SSO login via the self-hosted DCR shim (no WorkOS dependency).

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

**Path C (Entra DCR shim): verified working end-to-end — use this one.** No prerequisite
setup beyond `terraform.tfvars` (below); unlike Path B there's no third-party tenant to
provision first, since the shim IS the authorization server. First apply builds a new
Docker image, a VNet-integrated Postgres Flexible Server, and two new Entra app
registrations, so expect a longer-than-usual first `make deploy`.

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

## Path C — real Entra SSO login via the self-hosted DCR shim

No third-party setup step here — the shim itself implements DCR and federates straight to
Entra, so there's nothing equivalent to `WORKOS-SETUP.md` to do first. Full design:
`DESIGN-oauth-entra-dcr-shim.md`.

1. **Turn off WorkOS, turn on the shim** in `terraform/terraform.tfvars` — a Terraform
   precondition rejects both being set at once:
   ```hcl
   workos_issuer          = ""     # must be empty
   entra_dcr_shim_enabled = true
   ```
   No secrets go in `tfvars` for this path either — the upstream client secret, the
   envelope-encryption KEK, the introspect/admin shared secrets, and the Postgres password
   are all generated and stored in Key Vault automatically by `entra_shim.tf`.

2. Deploy:
   ```bash
   make plan     # expect: entra-shim container app, Postgres Flexible Server + VNet
                 # integration, 2 new Entra app registrations, pol-group-entra-shim,
                 # shim-oauth-api + shim-admin-api on APIM
   make deploy   # longer than usual first time — new image build/push + Postgres
   ```
   Grab two outputs afterward:
   ```bash
   terraform -chdir=terraform output entra_shim_fqdn
   terraform -chdir=terraform output -raw entra_shim_admin_subscription_key   # sensitive
   ```

3. **One manual Entra step Terraform can't do**: the first user to sign in will hit a
   one-time consent screen for "Access MCP Weaviate" (expected — §5 of the design doc).
   Nothing to pre-configure; don't be surprised by it.

4. **Assign yourself an App Role** — Free tier, individual assignment (§9), no P1 needed:
   - Portal: Entra ID → Enterprise Applications → `mcpwv-api` → Users and groups → Add →
     your user → pick the `UG1` app role.
   - Or script it for real scale: `entra-shim/scripts/assign_role.py` (needs a separate,
     minimally-privileged Graph app registration with `AppRoleAssignment.ReadWrite.All` —
     not created by Terraform, set up once when you're ready to automate this).

   > ⚠️ **Not the security groups.** `mcpwv-UG1`…`UG4` exist, and `terraform output
   > security_group_ids` will happily print them, but on this path nothing reads the
   > `groups` claim — the shim's introspection response carries **App Role values** only.
   > Adding yourself to the group instead of assigning the role gets you a successful
   > login and then a **403 with no explanation**. Full detail and every way to assign:
   > `IDENTITY-AND-ONBOARDING.md`.

5. Register with **no header** — same DCR discovery flow as Path B, but against the shim:
   ```bash
   APIM=$(terraform -chdir=terraform output -raw apim_gateway_url)
   claude mcp add --transport http ug1-shim "$APIM/mcp/UG1/"
   ```

| Step | Expect |
|---|---|
| first use after add | 401 → Claude discovers `.well-known/oauth-protected-resource` → shim's `/authorize` → real Entra login → (first time only) shim's own one-time consent page → back to Claude Code, working |
| after login | opaque tokens stored; subsequent use needs no login (silent refresh through the shim) |
| UG1 user → `UG1` tool | **200** |
| non-UG1 user → `UG1` tool | **403**, not data — confirm this negative case, not just the happy path |
| `claude mcp list` | ✓ Connected, no header configured |

6. **Test revocation** — the whole reason this design exists over passthrough tokens:
   ```bash
   export SHIM_ADMIN_SUBSCRIPTION_KEY=$(terraform -chdir=terraform output -raw entra_shim_admin_subscription_key)
   python3 entra-shim/scripts/revoke_user.py --gateway-url "$APIM" --sub <your-entra-oid>
   ```
   Get your `oid` from a decoded token (jwt.ms) or `az ad user show --id <upn> --query id -o tsv`.
   Immediately retry a tool call — expect an instant 401, not an eventual one.

7. **Seed the cloud** so tools return real content instead of `[]` (see the Data note
   below for the mechanics). You need the **Ingest.Write** app role in addition to a
   group role — they are separate assignments:
   ```bash
   MY_OID=$(az ad signed-in-user show --query id -o tsv)
   API=$(terraform -chdir=terraform output -raw api_app_id)
   SP=$(az ad sp show --id "$API" --query id -o tsv)
   ROLE=$(az ad app show --id "$API" --query "appRoles[?value=='Ingest.Write'].id | [0]" -o tsv)
   az rest --method post \
     --url "https://graph.microsoft.com/v1.0/users/$MY_OID/appRoleAssignments" \
     --body "{\"principalId\":\"$MY_OID\",\"resourceId\":\"$SP\",\"appRoleId\":\"$ROLE\"}"
   ```
   Then verify the token actually carries the role **before** seeding — consent success
   and role presence are two different things, and a token missing `roles` 403s at the
   ingest policy:
   ```bash
   TOK=$(az account get-access-token --resource "api://$API" --query accessToken -o tsv)
   python3 -c "import sys,json,base64;p=sys.argv[1].split('.')[1];p+='='*(-len(p)%4);\
c=json.loads(base64.urlsafe_b64decode(p));print('aud',c.get('aud'));print('roles',c.get('roles'))" "$TOK"
   ```
   Expect `roles` to include `Ingest.Write`. Azure AD changes take a minute or two to
   propagate — if it's missing right after assignment, wait and re-mint before assuming
   something is broken.

8. **Rollback if anything's wrong**: flip `entra_dcr_shim_enabled = false`, restore
   `workos_issuer`, `make deploy`. WorkOS's Terraform was never touched by this path and
   comes back as-is.

### Path C gotchas — all of these were hit live on 2026-07-22, all now fixed in code

Listed because a fresh `apply` into a **new tenant** will re-encounter the environmental
ones, and because each cost a deploy cycle to find. Nothing here needs action on an
existing deployment; it's a map of why the config looks the way it does.

| Symptom | Cause | Where it's fixed |
|---|---|---|
| `HTTP 404 ... Invalid OAuth error response` at discovery | RFC 8414 §3.1: when the issuer has a path, the well-known segment is **inserted** (`/.well-known/oauth-authorization-server/shim-oauth`), not appended | `entra_shim.tf` AS-metadata `url_template` |
| `redirect_uri 'http://localhost:PORT/callback' rejected` | Claude Code's real client sends `localhost`, not an IP literal; strict RFC 8252 §7.3 reading rejected it | `entra-shim/app/redirect_uri.py` |
| `redirect_uri not registered` on a later login | Native clients bind an **ephemeral** callback port; RFC 8252 §7.3 requires allowing any port for loopback | `redirect_uri.matches_registered` |
| `RBAC: access denied` in the browser after Entra login | Entra redirects the **user's browser** to the callback, but it pointed at the container FQDN, whose ingress only allows APIM's IPs | `entra_shim.tf` — callback goes through APIM |
| `jwt InvalidIssuerError` | Entra issues **v1-format** tokens by default (`iss` = `sts.windows.net`) even via the v2 endpoint | `identity.tf` `requested_access_token_version = 2` |
| `jwt InvalidAudienceError` (right after the above) | v2 tokens carry the **bare app ID** as `aud`, not `api://<id>` | `entra-shim/app/entra_client.py` |
| `/ingest` 401s once the shim is enabled | Same v1/v2 split — the ingest policy only listed the v1 issuer/audience pair | `pol-ingest.xml.tftpl` (now accepts both) |
| `AADSTS65001` minting an ingest token | Azure CLI isn't consented for a custom API by default | `identity.tf` `azuread_application_pre_authorized.azure_cli`; manual escape hatch: `az login --scope "api://<api_app_id>/.default"` |
| Code edits don't reach the cloud | Image builds re-trigger only on a **tag change** or Dockerfile edit, not source edits | bump `mcp_image_tag` / `entra_shim_image_tag` in tfvars |

**What still can't be verified without a real login**: Entra's consent-screen behavior and
Graph role-propagation timing. Everything else in the chain now has either a test or a
live-verified fix behind it.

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
# -> seeding 29 chunks: 5 public + 6 UG1, 6 UG2, 6 UG3, 6 UG4
# -> seed: 200 {'ingested': 29}
```
Now a `UG1` member asking *"how much revenue last quarter?"* gets the Q1/Q2 earnings chunk,
and Claude picks the tool from its description — no "use the UG1 tool" needed.

> ⚠️ **Seeding is additive, not an upsert.** Each run inserts fresh objects, so running it
> twice gives you duplicate chunks (and doubled-looking results). To reseed cleanly, delete
> the `DocumentChunk` collection first and let the service recreate it.

> The local container does the embedding and bakes its code at **build** time
> (`build: ../mcp`), so after editing anything under `mcp/app/` run
> `docker compose -f local/docker-compose.yml up -d --build` before seeding, or you will
> seed the old content.

**Content ↔ tool-description contract:** `mcp/app/topics.py` is the single source for both
the seeded chunks and the tool descriptions an agent routes on (including the public tool),
so the two cannot drift. Each entry carries `label`/`blurb`/`keywords`/`examples`/`docs`,
and every claim in the first four must be answerable from that entry's own `docs`. If you
add a domain or reword a description, update the chunks in the same edit.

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
