# Identity, onboarding, and the token zoo

How a person gets access: who grants it, how, what stores what, and what every credential
in the flow actually is.

Scope: the **Entra DCR shim** path (`entra_dcr_shim_enabled = true`). Concrete IDs
regenerate on every `terraform apply` — read them from `terraform output`.

---

## 1. How access is granted

Access comes from an Entra **App Role assignment** on the `mcpwv-api` application. The
role's *value* is a plain string (`UG1`), and that exact string travels the whole chain
unchanged:

```
appRoleAssignment on mcpwv-api
  → Entra access token, `roles: ["UG1"]`
  → shim /introspect response, `roles: ["UG1"]`
  → APIM sets X-Auth-Groups: UG1   (and 403s if the mount's group is absent)
  → mcp/app/auth.py:resolve_groups() → ["UG1"]
  → Weaviate filter: securityGroups contains_any ["UG1"]
  → only UG1-tagged chunks come back
```

One string, six hops, no translation step. That is why the role values in `identity.tf`,
the mount names in `var.security_groups`, and the `securityGroups` tags on seeded chunks
are all literally the same list.

### What must be true for a user to work

1. **The user exists in the Entra tenant** — member or B2B guest.
2. **The user holds an `appRoleAssignment`** with `appRoleId` = one of the roles declared
   on `azuread_application.api` (`identity.tf`: `UG1`…`UG4`, plus `Ingest.Write` for
   anyone who seeds data), and `resourceId` = the **object ID of the `mcpwv-api` service
   principal**.
3. **Consent**, granted automatically on first login, twice: Entra's own consent for
   `mcpwv-entra-shim-upstream` (`access_as_user offline_access openid`), then the shim's
   per-device interstitial (recorded as `devices.consent_given_at`). An admin can
   pre-consent the first tenant-wide to skip that prompt.

Those three are the whole onboarding surface — everything downstream is already wired.

---

## 2. Who can grant it

| Task | Minimum privilege |
|---|---|
| Create the user | **User Administrator** |
| Assign the App Role | **Cloud Application Administrator**, or **Owner** of `mcpwv-api` |
| Same, unattended | A service principal with **`AppRoleAssignment.ReadWrite.All`** (application permission, admin-consented) |
| Tenant-wide consent for the shim app | **Privileged Role Administrator** |
| Revoke devices | Whoever holds `terraform output entra_shim_admin_subscription_key` |

`entra-shim/scripts/assign_role.py` is built for row 3, and its docstring insists that be
a **separate, minimally-privileged identity** from the shim's upstream app — the shim's
client secret should only ever buy Entra tokens, never hand out roles.

---

## 3. Granting it

### Portal

Create: **Entra ID → Users → New user**.

Assign: **Entra ID → Enterprise applications → `mcpwv-api` → Users and groups → Add
user/group** → pick user → **Select a role** → `UG1`.

Two blades are involved by design: **App registrations** holds the *application object*,
where roles are **defined**; **Enterprise applications** holds the *service principal*,
where roles are **assigned**. Same app, two views.

### CLI + Graph

```bash
az ad user create --display-name "Alice Example" \
  --user-principal-name alice@<tenant>.onmicrosoft.com \
  --password '<initial>' --force-change-password-next-sign-in true

API_OBJ=$(az ad app list --display-name mcpwv-api --query "[0].id" -o tsv)
SP_OBJ=$(az ad sp list  --display-name mcpwv-api --query "[0].id" -o tsv)
ROLE_ID=$(az ad app show --id "$API_OBJ" --query "appRoles[?value=='UG1'].id | [0]" -o tsv)
USER_ID=$(az ad user show --id alice@contoso.com --query id -o tsv)

az rest --method POST \
  --uri "https://graph.microsoft.com/v1.0/users/$USER_ID/appRoleAssignments" \
  --headers "Content-Type=application/json" \
  --body "{\"principalId\":\"$USER_ID\",\"resourceId\":\"$SP_OBJ\",\"appRoleId\":\"$ROLE_ID\"}"

# confirm
az rest --method GET --uri "https://graph.microsoft.com/v1.0/users/$USER_ID/appRoleAssignments"
```

Assignment goes through Microsoft Graph — `az rest` above, or Graph PowerShell:
`New-MgUserAppRoleAssignment -UserId <id> -PrincipalId <id> -ResourceId <sp-object-id>
-AppRoleId <role-id>`.

### Bulk, from a roster

```bash
export GRAPH_TENANT_ID=... GRAPH_CLIENT_ID=... GRAPH_CLIENT_SECRET=...
python3 entra-shim/scripts/assign_role.py roster.csv \
  --resource-app-object-id "$API_OBJ" --resource-sp-object-id "$SP_OBJ"
```

```csv
upn,role
alice@contoso.com,UG1
bob@contoso.com,UG2
```

Same Graph endpoint and body as above, idempotent, meant to run off an HR export. It
**adds** assignments; withdrawing access is the separate offboarding action in §8.

---

## 4. Where every piece of state lives

| Data | System of record |
|---|---|
| User identity, password, MFA | **Entra ID** |
| Role *definitions* (`UG1`…`UG4`, `Ingest.Write`) | **Entra app registration `mcpwv-api`** — `identity.tf`, GUIDs from `random_uuid.app_role` |
| Role *assignments* (user → role) | **Entra**, `appRoleAssignments` on the user, targeting the `mcpwv-api` **service principal** |
| Which groups exist at all | `var.security_groups` in `terraform.tfvars` — drives App Roles, MCP mounts, APIM operations, and seeded tags from one list |
| Shim's upstream client ID + secret | **Entra app `mcpwv-entra-shim-upstream`**; secret in **Key Vault** (`entra-shim-upstream-client-secret`) |
| Per-device registrations (synthetic `client_id`, redirect URIs, expiry) | **Postgres `devices`**, created by `POST /register` |
| Real Entra access + refresh tokens | **Postgres `devices`**, AES-256-GCM envelope-encrypted; per-record DEK wrapped by a KEK held only in Key Vault |
| Device-facing opaque tokens | **Postgres `devices`** — SHA-256 hashes, plus `previous_opaque_refresh_token_hash` for reuse detection |
| In-flight login state (PKCE, `state`, redirect URI) | **Postgres `auth_sessions`**, 10-min TTL |
| Shim's own auth code | **Postgres `shim_auth_codes`**, hash only, 120s, single-use |
| Audit trail | **Postgres `audit_log`**, append-only |
| Introspect + admin secrets, KEK, DB URL | **Key Vault** → Container App secrets via user-assigned managed identity. Policy XML references them as `{{named-value}}` |
| Introspection results | **APIM cache**, a few seconds, keyed on the bearer token |
| Document → group tags | **Weaviate**, `securityGroups` on each chunk |
| Which group a request is for | **The URL path** — `/mcp/UG1/`, so APIM can gate on it before Python runs |

The Postgres DB is the crown jewel — envelope-encrypted refresh tokens for every device of
every employee. Hence VNet-delegated, `public_network_access_enabled = false`.

---

## 5. The three `client_id`s

All GUIDs, all different things.

| Name | Identifies | Source | Where it shows up |
|---|---|---|---|
| **Resource app client ID** | The protected API, `mcpwv-api` | `terraform output api_app_id` | The **audience** of the Entra token. Scope `api://<id>/access_as_user`. With `requested_access_token_version = 2` the `aud` claim is the bare GUID |
| **Upstream client ID** | The shim, as a confidential OAuth client to Entra | `azuread_application.shim_upstream` | `ENTRA_UPSTREAM_CLIENT_ID`; sent with the client secret on every Entra `/token` and refresh |
| **Synthetic device client ID** | One MCP client install (one Claude Code, one machine) | `db.new_client_id()` at `POST /register` | Returned to the client by DCR; primary key of `devices`; sent on `/authorize` and refresh. Scoped entirely to the shim's own database |

That third one is why the shim exists: MCP clients require RFC 7591 dynamic registration,
so the shim mints throwaway client IDs on demand and multiplexes all of them onto the
**one** static Entra app.

---

## 6. Every token in the flow

**Identifiers:** `tenant_id`; **`oid`** — the user's Entra object ID, mapped to `sub` by
`extract_claims` and the key `revoke_user.py` takes (stable across UPN changes, which is
why it's the key); `preferred_username`/`upn`, stored on `devices.upn` for readable audit;
App Role values (`"UG1"`) — the authorization currency.

| # | Token | Format / TTL | Notes |
|---|---|---|---|
| 1 | **Device PKCE verifier + S256 challenge** | Challenge stored in `auth_sessions` | Client holds the verifier |
| 2 | **Shim's upstream PKCE verifier + challenge** | `secrets.token_urlsafe(32)` | A *second, independent* handshake — shim only, in `auth_sessions.upstream_verifier` |
| 3 | **`state` × 2** | `device_state` (client's, echoed back) and `upstream_state` (shim's, correlates the Entra callback) | Held separately, so each leg validates its own |
| 4 | **Entra authorization code** | Short-lived, single-use | Arrives at `/callback` via the user's browser |
| 5 | **Entra access token** | **JWT**, RS256, JWKS-verified. `iss = login.microsoftonline.com/{tid}/v2.0`, `aud` = bare resource client ID, carries `roles`/`oid`/`exp` | Stays inside the shim, encrypted at rest |
| 6 | **Entra refresh token** | Opaque Microsoft blob, long-lived | Encrypted at rest; the mechanism behind role re-evaluation |
| 7 | **Upstream client secret** | Key Vault → Container App secret env var | Shim only |
| 8 | **Shim authorization code** | Opaque, 120s, single-use, hash stored | Handed to the client in the loopback redirect |
| 9 | **Shim opaque access token** | 32 random bytes, base64url. 900s. SHA-256 hash stored | **What the MCP client sends as `Bearer`.** Resolved to an identity by the shim's DB on each request |
| 10 | **Shim opaque refresh token** | Same shape; rotates on **every** use. Current + previous hash retained | Replay of the previous one is a theft signal → device revoked + `reuse_detected` audit entry |
| 11 | **Introspect shared secret** | `x-shim-secret` header, APIM → shim | Key Vault → APIM named value |
| 12 | **Admin shared secret** | `x-shim-admin-secret` header | Key Vault → APIM named value |
| 13 | **APIM subscription key** | `Ocp-Apim-Subscription-Key`, gates the `shim-admin` API | `terraform output entra_shim_admin_subscription_key` |
| 14 | **`X-Auth-Groups`** | A header APIM sets from the introspection response, having stripped the inbound `Authorization` | The only authorization signal the MCP container receives |

The decision worth naming: **the client's token is opaque, and APIM resolves it by calling
`/introspect` on every request** (cached for seconds). That round trip is what buys real,
immediate per-device revocation, and it is the reason the shim needs a database at all.

---

## 7. First login, end to end

1. Admin assigns the `UG1` App Role (§3).
2. Client fetches `/.well-known/oauth-protected-resource`, then
   `/.well-known/oauth-authorization-server/shim-oauth` — RFC 8414 §3.1 *inserts* the
   well-known segment between host and path.
3. `POST /register` → shim mints a synthetic `client_id`, row in `devices`.
4. Client calls `/authorize` with its PKCE challenge and
   `http://localhost:<ephemeral>/callback`.
5. Shim stores an `auth_sessions` row, generates its **own** PKCE pair, 302s the browser
   to Entra.
6. User signs in — password, MFA and Conditional Access are all handled by Entra.
7. Entra consent screen, once ever per user.
8. Entra redirects the browser to `<apim>/shim-oauth/callback`, routed through APIM since
   the browser arrives from the user's own IP.
9. Shim exchanges the code (client secret + its own verifier) for real Entra tokens,
   JWKS-verifies, extracts `oid`/`roles`/`exp`, envelope-encrypts both into `devices`.
10. First login only: the shim's consent interstitial, CSRF-bound to `session_key`.
11. Shim issues its own opaque auth code, redirects to the loopback URI.
12. `POST /token` (form-urlencoded) with code + verifier → PKCE verified, opaque access +
    refresh tokens minted, hashes stored.
13. Every tool call: `Bearer <opaque>` → APIM → `POST /introspect` →
    `{active, sub, roles, exp}` → 200 when `roles` contains this mount's group (401 when
    the token is inactive, 403 when the role is absent), rate-limit keyed on `sub`, set
    `X-Auth-Groups`, strip `Authorization`, forward.
14. MCP container re-checks membership, filters Weaviate on `securityGroups`, returns
    that group's chunks.

---

## 8. Propagation, revocation, offboarding

- **New role, new login:** effective immediately.
- **New role, existing device:** effective at the next refresh — within the ~15-minute
  opaque token TTL. The shim re-runs `extract_claims` on *every* refresh, so each refresh
  re-reads the user's current roles from a freshly issued Entra token.
- **Role removed:** same ≤15-minute bound, plus a few seconds of APIM introspection cache.
- **Immediate device kill:**

  ```bash
  export SHIM_ADMIN_SUBSCRIPTION_KEY=$(terraform output -raw entra_shim_admin_subscription_key)
  python3 entra-shim/scripts/revoke_user.py \
    --gateway-url https://<apim>.azure-api.net \
    --sub $(az ad user show --id alice@contoso.com --query id -o tsv)
  ```

  Flips `revoked` on every device for that user; the next introspection returns
  `active: false`.

**Offboarding is these two actions together**, as `revoke_user.py`'s docstring states:
remove the Entra App Role assignment, *and* revoke the devices. The first closes future
logins and re-registrations; the second closes the live session immediately rather than at
the end of the token's TTL.

---

## See also

- `DESIGN-oauth-entra-dcr-shim.md` — why the shim exists, full design rationale, and §11's
  hardening roadmap
- `DEPLOY-AND-TEST.md` — Path C deploy/test steps and the gotchas table
- `ARCHITECTURE.md` §7 — the Azure topology the shim adds
- `DESIGN-per-group-tools.md` — why the group lives in the URL path
