# Design — Self-hosted DCR shim in front of Entra ID (replaces WorkOS)

**Status (2026-07-22): implemented, not yet deployed or tested against a real tenant.**
Code lives in `entra-shim/` (FastAPI service) and `terraform/entra_shim.tf` +
`terraform/identity.tf` (extended) + `terraform/templates/pol-{group-entra-shim,
shim-public,shim-admin,oauth-authorization-server}.xml.tftpl`, all gated behind
`var.entra_dcr_shim_enabled` (default `false` — a default `terraform apply` is
unaffected). The existing WorkOS implementation (`oauth.tf`, `pol-group-workos.xml.tftpl`,
`DESIGN-oauth-workos.md`) is untouched and still what's on disk; the two paths are
mutually exclusive (enforced by a Terraform precondition) and this one only takes effect
if you flip the flag. Branch `feat/mcp-oauth-entra-bridge`.

**What's verified vs. not:** all security-critical logic (PKCE S256 verification, opaque
token generation/hashing, envelope encryption, refresh-token rotation + reuse detection,
redirect_uri validation, the full register→authorize→callback→consent→token→introspect→
refresh→revoke flow) has real pytest coverage — 60 tests, `cd entra-shim && pytest`. Real
Entra network calls (token exchange, JWKS-verified claim extraction, refresh) are
mocked in those tests, since there's no tenant to exercise them against. `terraform
validate` passes. **Not verified, and can't be without a real `terraform apply` +
browser login:** actual Entra consent behavior, real JWKS signature validation end to
end, real Graph App Role assignment/propagation timing, the APIM↔shim `send-request`
policy wiring, and whether the Postgres Flexible Server + VNet/DNS setup actually comes
up clean on `apply`. Reuse-detection's one genuinely hard-to-exercise-honestly branch
(refresh-token theft) has direct unit coverage instead of relying on ever hitting it by
accident in production.

**The one architectural fork (device-facing token shape, §6) is now decided: shim-minted
opaque tokens + introspection, for real per-device revocation.** A security/scalability
review (2026-07-22) found the opaque-token design didn't fully deliver on its own
justification — no user-level revoke-all, an unstated dependency for role-change
propagation to actually work, no refresh-token rotation, and a rate-limit bug in §7 —
plus a caching trade-off that had been decided but under-examined. §6, §7, §8, and §9
below now incorporate the fixes. Remaining open items are implementation-level details
(§11), not architecture decisions — see §11 before writing code.

## 1. Goal (recap)

Same as the WorkOS design: browser SSO once per device, silent refresh thereafter, real
DCR so any number of employee devices can connect without an admin manually registering
each one. Difference from WorkOS: federate directly to Entra ID ourselves instead of via
a third-party AuthKit, because the WorkOS DCR+PKCE flow hit an unresolved blocker
(never root-caused — infra was destroyed before it could be reproduced).

## 2. Why not the "thin shim" originally proposed

Earlier planning in this thread assumed a *thin* shim: implement only `POST /register`,
let `/authorize` and `/token` pass straight through to Entra untouched. Checked this
against two independent real implementations of the same problem (Obot's Entra-specific
DCR guide, IBM's ContextForge MCP gateway) — **neither works this way.** Both proxy all
three endpoints and use **one static, pre-registered upstream Entra app**, not a
dynamically-Graph-created app per device. The MCP spec's own "Confused Deputy Problem"
section describes this exact shape by name and imposes requirements on it. Building the
thin/dynamic-per-device version we originally sketched would have no working precedent —
this design follows the proven shape instead.

Concretely, this drops:
- The Graph `Application.ReadWrite.All` privilege on the shim (no more real app-creation
  privilege at all).
- Per-device Entra app registrations and their GC/lifecycle burden.
- The "does split-host AS metadata work with Claude Code" open question — moot, since
  nothing is split-host anymore.

And it **improves** consent UX: with one static upstream app, a user consents once ever
(Entra caches per user+client+resource), not once per device as the dynamic-app version
would have required.

## 3. Components

| Component | Created | Holds | Notes |
|---|---|---|---|
| **Resource app** | Once, by hand (Terraform) | App Roles `UG1`–`UG4` (value = literal string), custom scope, per-user `appRoleAssignments` | Unchanged from earlier planning. Confirmed via Microsoft docs + independent write-up: the `roles` claim survives a resource-app/client-app split — this is documented, stable behavior, not assumed. |
| **Static upstream client app** (the shim's own identity to Entra) | Once, by hand | A real `client_secret` (confidential client — lives server-side only, never shipped to a device) | The *only* app the shim ever registers with Entra. Fixed HTTPS redirect URI pointing back at the shim's own callback (not localhost — that's the device-facing leg, see §6). |
| **Shim service** | New container, same Container Apps environment as the existing MCP backend | Its own small device registry (DB) | Full OAuth proxy: exposes `/register`, `/authorize`, `/token` to devices; internally, a normal confidential OAuth client to Entra. |

No per-device Entra objects exist at all. "Which device is this" is purely a row in the
shim's own database, keyed by a synthetic `client_id` the shim itself generates at
`/register` time — never sent to or known by Entra.

## 4. End-to-end flow

```
1.  Claude Code → shim:  POST /register  {redirect_uris: [http://localhost:PORT/cb], ...}
    Shim validates redirect_uri (RFC 8252 loopback only — see §9), creates a device-registry
    row, returns a synthetic client_id. Entra is not contacted.

2.  Claude Code → shim:  GET /authorize?client_id=<synthetic>&code_challenge=...&
                          redirect_uri=http://localhost:PORT/cb&state=...
    Shim stores this request's PKCE challenge/state/redirect_uri server-side (correlated by
    a shim-generated session key), then redirects the browser to Entra's REAL /authorize,
    using the STATIC upstream app's client_id + the shim's own fixed callback redirect_uri
    + the resource app's scope + offline_access (needed for a refresh token — see §9).

3.  User signs in at Entra (real corporate creds/MFA). First time ever for this user: one
    consent screen, Entra-cached from then on for every device (see §7 for the separate,
    shim-side per-device notice this doesn't replace).

4.  Entra → shim's fixed callback:  authorization code (bound to the STATIC app).

5.  Shim → Entra /token:  exchanges that code (with the static app's client_secret) for a
    real Entra access_token + refresh_token, carrying the roles claim.

6.  Shim mints its OWN authorization code (opaque, short-lived, bound to the ORIGINAL
    device-side PKCE challenge from step 2) and redirects the browser back to the device's
    localhost redirect_uri with it — completing the device-facing half of the handshake.

7.  Claude Code → shim:  POST /token  {code, code_verifier}
    Shim validates the device-side PKCE verifier against the challenge stored in step 2.

8.  Shim → Claude Code:  a token. What shape this is is §8 — the open decision.

9.  Claude Code → APIM:  Bearer <token> → validate → forward to backend.
```

This is a double-hop PKCE proxy (device↔shim, shim↔Entra) — standard shape for this
pattern, not novel.

## 5. Consent — two separate layers, don't conflate them

- **Entra's own consent** (step 3): once per user, ever, across all their devices — a
  side effect of there being one static upstream client now.
- **The shim's own per-device consent, required separately by the MCP spec's Confused
  Deputy section**: because Entra's consent is now cached per-user (not per-device), a
  second device belonging to an already-consented user would sail through Entra with no
  prompt at all. The spec explicitly requires the proxy itself to get consent for *each*
  newly dynamically-registered client before forwarding. Plan: the shim shows its own
  one-time interstitial the first time a given synthetic `client_id` completes a login —
  a simple static confirmation page ("Authorize this new device to access MCP Weaviate as
  you? — Continue"), no additional Entra round-trip needed.

## 6. Device-facing token shape — DECIDED: shim-minted opaque tokens

**Decision: opaque tokens, for real per-device revocation.** The shim keeps the real
Entra access_token + refresh_token server-side (in its device registry) and hands the
device its own opaque, random, revocable bearer tokens instead — never the real Entra
tokens. This is the entire reason this design exists instead of the simpler
shared/passthrough shape; passthrough would have quietly abandoned that property (a
refresh token issued to the one static upstream app can't be selectively invalidated per
device at the Entra layer — the only lever would've been "revoke all sign-in sessions"
for the whole *user*, logging out every device at once).

**Token format:** both the opaque access token and opaque refresh token are
high-entropy random strings (CSPRNG, ≥256 bits, base64url), carrying no embedded
structure or meaning — purely a lookup key into the shim's device registry. Store only a
**hash** of each token in the DB (never the raw value), same principle as password/session
storage — a DB read doesn't hand over usable bearer tokens.

**What the device registry stores per device**, extended from §3/§4:
`opaque_access_token_hash`, `opaque_refresh_token_hash`, the real Entra access_token +
refresh_token, the `roles`/`sub`/`exp` claims, a `revoked` flag, and a `refresh_used`
flag (see rotation below).

**Encryption at rest — envelope encryption, not a bare "encrypted" column.** The real
Entra tokens are encrypted with a per-record data-encryption key (DEK), and the DEK
itself is wrapped by a Key Vault-held key-encryption key (KEK) — the key must never live
in the same store as the data it protects. This matters more here than it would have in
the WorkOS or thin-shim designs: this table now centralizes live refresh tokens for
every device of every employee in the org, making it the single highest-value target in
the whole system. A DB breach without this separation is an org-wide impersonation
event, not a per-device one.

**Claims are re-extracted on every token exchange with Entra, not just at initial mint.**
This is the load-bearing detail the original version of this section left unstated:
every time the shim gets a fresh access token from Entra — the *initial* exchange in
step 5 **and every subsequent refresh** — it must re-decode `roles`/`sub`/`exp` and
overwrite the cached values in the device registry. If refresh only rotated the opaque
access token without rewriting these cached claims, an admin's role revocation would
never actually reach an introspection response, and the "bounded ~15 min propagation"
claim below would be a no-op rather than a real guarantee. Implement this as one code
path shared by both the initial exchange and every refresh, so it can't drift.

**Refresh token rotation + reuse detection.** Each use of an opaque refresh token
invalidates it (set `refresh_used`) and the shim issues a new one — single-use, mirroring
Entra's own refresh token behavior. If an already-used opaque refresh token is ever
presented again, treat it as a theft signal, not a client bug: set `revoked = true` on
that device row immediately, don't just reject the one request. Without this, a stolen
refresh token is usable indefinitely until an admin happens to notice and revoke the
device by hand.

**New endpoint: `POST /introspect`** (RFC 7662-shaped, not a public/device-facing
endpoint — internal only). APIM calls this on every API request instead of local
`validate-jwt`. Request carries the opaque access token; response is `active: true/false`
plus the cached `roles`/`sub`/`exp` if active. Requires the caller (APIM) to present a
fixed shared-secret header (stored in Key Vault) — this endpoint must not be reachable by
anything other than APIM itself.

**Introspection caching — decided: a short TTL, not zero.** Cache introspection
responses at APIM for 3-5 seconds rather than not at all. With the opaque access token
already capped at ~15 min, a few extra seconds of staleness costs nothing meaningful
against the bounded-propagation guarantee already accepted below — but zero caching
makes the shim and its DB a hard, uncached, per-request dependency for *every* MCP tool
call across the whole org, which is a bigger availability and scalability risk than a
few seconds of staleness. The **instant, full-device** and **instant, all-devices**
revocation paths below must bypass this cache explicitly — an admin revoke action should
actively purge the affected cache entries (or entries keyed by that `sub`), not just wait
out the TTL, so "revoke now" stays actually instant while ordinary traffic gets the
throughput benefit of the cache.

**No JWKS/signing infrastructure needed on the shim** — still true. Introspection returns
plain JSON from a DB lookup, not a signed token; the shim never becomes a token *issuer*
in the JWT sense.

**Revocation propagation, three layers:**
- **Instant, full-device:** flip `revoked` on a device's registry row and purge its
  introspection cache entry → every subsequent introspection call for it fails
  immediately, regardless of token expiry.
- **Instant, all-devices-for-a-user (new):** an internal-only admin operation — not
  device-facing — that sets `revoked = true` on every device-registry row sharing a given
  `sub` in a single action, and purges all cache entries for that `sub`. This is what
  offboarding a terminated employee actually needs: one action, not hunting down every
  device row they ever registered. The original per-device-only flag left this case
  uncovered.
- **Bounded, role-change:** opaque access tokens are kept short-lived (e.g. 15 min),
  forcing frequent silent refresh through the shim. Confirmed via Microsoft's own
  documentation: **"When an app uses a refresh token, Microsoft Entra ID reevaluates its
  authorization policies, and if the user is still authorized, issues a new access
  token."** So an admin revoking a user's App Role assignment propagates automatically
  within one token lifetime (~15 min), *provided* the re-extraction rule above is
  actually implemented on the refresh path — on top of the two instant kill switches
  above.

## 7. APIM policy change required

`pol-group-workos.xml.tftpl`'s `validate-jwt` block is replaced with a `send-request`
call to the shim's `/introspect` (carrying the shared secret + the caller's opaque
token, subject to §6's short-TTL cache), branching on the JSON response instead of local
signature validation. The `roles`-claim-contains-this-mount's-role check and
`X-Auth-Groups` header injection stay structurally the same, just reading from the
introspection response instead of a decoded `Jwt` variable.

**`rate-limit-by-key` does NOT stay the same — needs an explicit fix.** Opaque access
tokens rotate on every refresh (~15 min). If the policy keys the rate limit on the
bearer token string itself (as it might naively be copy-pasted from the JWT version),
every refresh silently resets that user's quota — `rate_limit_retrieve = 100/60s` would
effectively become unlimited for any client that refreshes often enough. Key the rate
limit on the `sub` field returned by `/introspect` instead, matching what the JWT-based
policy keyed on the decoded token's `sub` today.

## 8. Security mitigations carried over from earlier planning

- `redirect_uris` at `/register`: only accept loopback forms — `127.0.0.1`, `::1`, and
  `localhost` — reject anything else. Originally planned as IP-literals-only per RFC
  8252 §7.3 (which flags `localhost` for DNS-resolution edge cases), but **corrected
  2026-07-22 against a real client**: Claude Code's actual MCP OAuth client sends
  `http://localhost:<port>/callback`, not an IP literal. Confirmed live (a real
  first-login attempt hit `SDK auth failed: ... redirect_uri '...localhost...'
  rejected` before this fix) rather than assumed — real client behavior overrides the
  stricter theoretical recommendation, since rejecting it just breaks the feature.
- Device-facing client is always public/PKCE-only (`token_endpoint_auth_method: none`),
  regardless of what a registration request asks for.
- `/register` routed through APIM, reusing the existing rate-limit-by-key pattern
  (per-IP), to blunt registration spam/tenant clutter — though with no per-device Entra
  object being created anymore, the blast radius of spam is much smaller than originally
  worried about (just rows in the shim's own DB, not real Entra objects).
- `offline_access` must be in the scope requested at step 2, or Entra issues no refresh
  token — silently breaking "no re-login."
- Abandoned/never-completed registrations: unconditional time-based expiry (e.g. 90 days)
  on device-registry rows; Claude Code re-registers automatically if its stored
  registration goes stale. Simple, no dependency on sign-in-log APIs.
- PKCE `code_challenge_method` must be `S256` only at both hops (device↔shim and
  shim↔Entra) — reject `plain` outright.
- `state` is generated and validated server-side at both hops, correlated the same way
  the device-side PKCE challenge already is (§4 step 2) — this prevents OAuth mix-up /
  authorization-code-injection attacks (RFC 9700) across the two hops, not just
  redirect_uri spoofing.
- The shim's own consent interstitial (§5) must be CSRF-protected: its "Continue" action
  is bound to the same server-held session key as the rest of the flow, not a bare link
  — otherwise it's forgeable by getting a signed-in victim to click a crafted URL.
- Append-only audit log, separate from the device registry: every registration, login,
  token refresh, and revocation (both per-device and all-devices-for-a-user). Required
  for any enterprise/compliance story, and the only way to answer "when was this device
  revoked and by whom" after the fact.
- The static upstream app's `client_secret` and the APIM↔shim introspection shared secret
  both live in Key Vault, never in app config or source — same rule this project already
  applies to the Jina embedding API key.

## 9. Admin protocol — individual user→role mapping (Free tier, confirmed)

Unchanged from earlier planning, confirmed by user preference to keep Free tier and
individual (not group) mapping: `POST /users/{id}/appRoleAssignments` has no Premium/P1
gating (that restriction is specifically on *group*-to-role assignment). Manual portal
assignment for small headcounts; a small script over a source-of-truth list (CSV/HR
export), using a separate minimally-privileged identity (`AppRoleAssignment.ReadWrite.All`
only), for real scale.

**Known gap: this is a point-in-time script run, not continuous reconciliation.** If an
admin forgets to run it promptly after someone leaves, that person's Entra role isn't
revoked until someone remembers — the shim's §6 all-devices-for-a-user revoke only helps
if someone actually invokes it. A periodic reconciliation job diffing the HR
source-of-truth against current `appRoleAssignments` (and triggering the §6 all-devices
revoke for anyone removed) would close this; not yet designed — tracked in §11.

## 10. What changes vs. current Terraform

Drops: WorkOS-specific pieces of `oauth.tf` (issuer/audience become Entra's), the
`role_slug = lookup(var.workos_role_slugs, ...)` computation in `apim.tf` (direct match
against `security_groups` names instead), SCIM/WorkOS org setup, `WORKOS-SETUP.md`'s
relevance, and the per-group mounts' `validate-jwt` block (→ `send-request` to
`/introspect`, §7). Reused: RFC 9728 protected-resource metadata pattern, overall APIM
structure, `security_groups` as the single source of truth for role names. New: the shim
container + Terraform for it (including its device-registry datastore), the static
upstream app + resource app registrations, the `/introspect` APIM policy, the
individual-assignment tooling.

## 11. Remaining open items

1. Exact shape of the shim's own per-device consent interstitial (§5).
2. Whether the tenant's user-consent settings actually allow self-consent for custom
   low-privilege scopes (quick portal check, not assumed) — Microsoft's documented
   default is yes, but not yet checked against this specific tenant.
3. Choice of datastore for the shim's device registry (not yet decided — needs to hold
   token hashes + envelope-encrypted Entra refresh tokens + revocation flags, and
   support the DEK/KEK split in §6; something like Azure Table Storage or a small
   Postgres instance would fit, not yet picked).
4. Shared-secret mechanism between APIM and the shim's `/introspect` endpoint — needs a
   concrete Key Vault-backed design, not yet detailed.
5. Opaque access token lifetime — 15 min used as a placeholder above; not yet tuned
   against real refresh-frequency/latency trade-offs.
6. Implementation of the introspection cache-purge path (§6): how an admin revoke action
   (per-device or all-devices) actively invalidates the corresponding APIM cache
   entries, rather than relying solely on the 3-5s TTL to expire them.
7. HR-source reconciliation job (§9): periodic diff against `appRoleAssignments`,
   triggering an automatic all-devices revoke for anyone removed — not yet designed.
