# Design — Real SSO login for the MCP endpoints (WorkOS AuthKit)

**Status:** implemented on branch `feat/mcp-oauth-entra-bridge`, behind `var.workos_issuer`
(empty = off, deploy unchanged). Phase 1 (metadata + variables) and Phase 2 (per-group
`validate-jwt` → WorkOS + name-based 403 + `GROUP_MAP` clear) are both written and
`terraform validate`-clean on both the off and on paths.

**Not yet verified** — this is deploy-only (no local APIM) and rests on **one contract you
must make WorkOS honor** (§5): the token's `${oauth_groups_claim}` claim is a multi-valued
claim whose values are the names in `var.security_groups` (`UG1`…). The POC token
(`WORKOS-SETUP.md` step 7) confirms WorkOS can emit that; if it emits GUIDs or a different
shape instead, the fix is `var.oauth_groups_claim` + a one-line tweak, not a redesign.

## 1. Goal

Replace "mint a bearer token by hand and paste it" with a real MCP Authorization flow:
Claude Code hits the endpoint → browser SSO to the user's **Entra ID** account **once** →
silent refresh thereafter. No tokens in config, no `X-Auth-Groups` by hand.

## 2. Why a provider (recap)

Entra ID has no Dynamic Client Registration (`/register`) and no Client ID Metadata
Document support; MCP clients require one of them. Rather than host our own OAuth server
in APIM (unverifiable, security-critical, and the reference doesn't even do refresh), we
put **WorkOS AuthKit** in the authorization-server role. WorkOS speaks MCP DCR + CIMD,
gives real refresh tokens, and **federates login + group membership to Entra via SSO +
SCIM** — so the user still authenticates with their corporate account.

## 3. Architecture

```
Claude ──1. no token──▶ APIM /mcp/UG1/ ──401 + WWW-Authenticate: resource_metadata──▶
Claude ──2. GET───────▶ APIM /.well-known/oauth-protected-resource  → { authorization_servers: [WorkOS] }
Claude ──3. DCR/CIMD──▶ WorkOS /register (or CIMD)      → client_id
Claude ──4. browser───▶ WorkOS /authorize ──▶ Entra SSO login (once)  ← user signs in here
WorkOS ◀─5. SCIM sync── Entra directory (group membership)
Claude ──6. code+PKCE─▶ WorkOS /token       → WorkOS access_token (+ refresh_token)
Claude ──7. Bearer────▶ APIM /mcp/UG1/  → validate-jwt (WorkOS issuer/JWKS) + groups claim → container
```

WorkOS issues the token; **APIM validates the WorkOS JWT**, not Entra's. Steps 3–6 are
entirely WorkOS's problem — no OAuth code we write or host.

## 4. What's coded vs configured

| | Where | Who |
|---|---|---|
| WorkOS tenant, Entra SSO connection, **SCIM** directory sync, group→claim mapping, enable DCR/CIMD | WorkOS + Entra dashboards | **you** (`WORKOS-SETUP.md`) |
| `/.well-known/oauth-protected-resource` metadata endpoint | APIM (`oauth.tf`, Phase 1) | done |
| `workos_issuer` / `workos_audience` / `oauth_groups_claim` variables | Terraform (Phase 1) | done |
| Per-group `validate-jwt` → WorkOS issuer/JWKS + `WWW-Authenticate` header + groups-claim 403 | APIM `pol-group` (Phase 2) | **pending token** |
| `GROUP_MAP` adjustment (see §6) | `mcp.tf` (Phase 2) | **pending token** |

## 5. Phase 2 — written to a defined claim contract

The Entra variant (`pol-group.xml.tftpl`) validates an Entra token and checks the `groups`
claim for the group's **object ID** (GUID). The WorkOS variant (`pol-group-workos.xml.tftpl`)
does the same shape of work against WorkOS:

- `validate-jwt`: `openid-config` = `${workos_issuer}/.well-known/openid-configuration`;
  `audience` = `var.workos_audience`; `issuer` = `var.workos_issuer`.
- 403 check: `var.oauth_groups_claim` must contain the mount's group **name** (`UG1`).
- No-token 401 carries `WWW-Authenticate: Bearer resource_metadata="…/.well-known/oauth-protected-resource"`
  so Claude discovers the AS and starts the login.
- `X-Auth-Groups` injected from the WorkOS claim.

**The contract (you make WorkOS honor it, runbook step 4):** the claim named by
`var.oauth_groups_claim` is a multi-valued JWT claim whose values are exactly the logical
names in `var.security_groups` (`UG1`…`UG4`) — not Entra display names like `mcpwv-UG1`,
not GUIDs. We *chose* names because WorkOS's JWT template is configurable, so this is a
contract we define on both ends, not a value we guess. The POC token just confirms WorkOS
actually emits it that way; if not, change `var.oauth_groups_claim` (name) and, if the
values are GUIDs, keep `GROUP_MAP` instead of clearing it (§6).

## 6. The `GROUP_MAP` gotcha (must not miss)

`GROUP_MAP` exists because Entra tokens carry group **GUIDs** that must be mapped to
names. A WorkOS token will almost certainly carry **names** (`UG1`) directly. If
`GROUP_MAP` is still set, `resolve_groups` treats a name as an unmapped key and **drops
it → every search returns `[]`**. So Phase 2 must **clear `GROUP_MAP`** (names pass
through) — or WorkOS must be configured to emit the GUIDs and `GROUP_MAP` kept. The POC
token tells us which. This is the single most likely silent breakage.

## 7. Verification (deploy-only)

None of this runs locally — APIM policies need a deployed APIM, and the loop needs the
WorkOS tenant + a browser. Verification is: `make deploy` → `claude mcp add` the gateway
URL → browser SSO to Entra → confirm silent refresh, and that a `UG1` user reaches `UG1`
but 403s on `UG2`. The POC (runbook) proves the claim flow *before* we wire Terraform.

## 8. Files

| File | State |
|---|---|
| `terraform/variables.tf` | +`workos_issuer`, `workos_audience`, `oauth_groups_claim` |
| `terraform/oauth.tf` | **new** — protected-resource metadata endpoint (gated on `workos_issuer`) |
| `terraform/templates/pol-oauth-protected-resource.xml.tftpl` | **new** |
| `terraform/templates/pol-group-workos.xml.tftpl` | **new** — WorkOS per-group variant (validate-jwt + name 403 + WWW-Authenticate) |
| `terraform/apim.tf` | `group_ops` picks `group-workos` + WorkOS vars when `oauth_enabled` |
| `terraform/mcp.tf` | `GROUP_MAP` cleared when `oauth_enabled` (§6) |
| `WORKOS-SETUP.md` | **new** — the dashboard runbook + the claim contract |
| `terraform/templates/pol-group.xml.tftpl` | unchanged — the Entra-direct variant, still used when OAuth is off |
