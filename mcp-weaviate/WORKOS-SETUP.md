# WorkOS + Entra setup runbook (the ~30 min only you can do)

This produces the three values Terraform needs (`workos_issuer`, `workos_audience`,
`oauth_groups_claim`) and — most importantly — a **decoded WorkOS token** that pins down
how your Entra group membership arrives. Do this against a WorkOS **staging** environment
first. See `DESIGN-oauth-workos.md` for the why.

## Two places you'll be working

Every step below is tagged with where you do it:

- 🟦 **[WorkOS]** — the WorkOS dashboard at `dashboard.workos.com`
- 🟥 **[Entra]** — the Microsoft Entra admin center at `entra.microsoft.com`
  (Enterprise Applications), where you're tenant admin.

The pattern for SSO and SCIM is always: WorkOS shows you some values → you paste them into
an Entra Enterprise App → you copy something back into WorkOS. You'll bounce between the two
tabs. Keep both open.

Exact menu labels drift as WorkOS/Entra update their UIs — the **section names** below are
what to look for; if a label is slightly different, match on intent.

---

## Step 1 — Create the WorkOS environment
**🟦 [WorkOS]**
1. Sign up at workos.com, select the **Staging** environment (top-left env switcher).
2. Go to **API Keys**. Copy the **Client ID** (`client_...`) and **API key** (`sk_...`).
   Keep the API key secret. *(You already did this part.)*

---

## Step 2 — Create the Organization
**🟦 [WorkOS]**
1. **Organizations** → **Create Organization** (e.g. "MCP Test").
2. Everything below (SSO + SCIM) is configured **inside this Organization**.

---

## Step 3 — SSO connection (Entra ↔ WorkOS login)
This links "log in with WorkOS" to your Entra ID.

1. **🟦 [WorkOS]** Open the Organization → **Single Sign-On** → **Configure** →
   choose **Microsoft Entra ID** (SAML). WorkOS now displays:
   - an **ACS URL** / redirect URL
   - a **SP Entity ID** / Audience URI
   Leave this tab open — you'll paste these into Entra next.
2. **🟥 [Entra]** Go to **Enterprise Applications** → **New application** →
   **Create your own application** → give it a name (e.g. "WorkOS MCP SSO") →
   **Integrate any other application (non-gallery)**.
3. **🟥 [Entra]** In that app → **Single sign-on** → **SAML**. In **Basic SAML
   Configuration**, paste:
   - **Identifier (Entity ID)** ← WorkOS's SP Entity ID
   - **Reply URL (ACS)** ← WorkOS's ACS URL
4. **🟥 [Entra]** In the SAML page, copy back to WorkOS:
   - **Login URL** (or **App Federation Metadata URL**)
   - the **certificate** (Base64) or metadata XML
5. **🟦 [WorkOS]** Paste those into the SSO connection to complete it.
6. **🟥 [Entra]** In the same app → **Users and groups** → **Add user/group** →
   assign your **test user**. (Only assigned users can log in.)

✅ Done when WorkOS shows the SSO connection as **Active / Linked**.

> **License gap (Entra ID Free / no P1):** the "Add user/group" picker on a Free-tier tenant
> only lets you select **individual users**, not groups — you'll see *"Groups are not
> available for assignment due to your Active Directory plan level."* That's fine for SSO;
> just assign the user. It matters more for Step 4 below — see the note there.

---

## Step 4 — SCIM directory sync (this is what carries group membership) ⭐
SSO login alone often does **not** carry full group membership. SCIM is the reliable path,
and it's the whole point of this runbook.

1. **🟦 [WorkOS]** Same Organization → **Directory Sync** → **Configure** →
   choose **Microsoft Entra ID (SCIM v2.0)**. WorkOS displays:
   - a **SCIM Endpoint URL**
   - a **Bearer Token**
   Leave this tab open.
2. **🟥 [Entra]** In your Enterprise App (the same one from Step 3) →
   **Provisioning** → **Get started** → set **Provisioning Mode = Automatic**.
3. **🟥 [Entra]** Under **Admin Credentials** paste:
   - **Tenant URL** ← WorkOS's SCIM Endpoint URL
   - **Secret Token** ← WorkOS's Bearer Token
   Click **Test Connection**, then **Save**.
4. **🟥 [Entra]** Still in **Provisioning** → **Users and groups** → assign the
   **test user AND a group** (the group that represents `UG1`). SCIM only syncs
   *assigned* users/groups.

   > **License gap (Entra ID Free / no P1):** if the group picker is greyed out with
   > *"Groups are not available for assignment due to your Active Directory plan level,"*
   > you can't assign the group directly. Workaround: in **Provisioning → Settings**,
   > change **Scope** from *"Sync only assigned users and groups"* to
   > **"Sync all users and groups."** This provisions every security group in the tenant
   > (including `UG1`) to WorkOS via SCIM without needing app-assignment of the group —
   > fine for a small test tenant, but worth tightening (back to assigned-only + P1) before
   > a real prod tenant. Still assign the **test user** individually as normal.
5. **🟥 [Entra]** Set **Provisioning status = On** and **Start provisioning** (or wait
   for the first cycle — the initial sync can take a few minutes).
6. **🟦 [WorkOS]** Back in **Directory Sync**, confirm the **user and the group**
   now appear.

✅ Done when the `UG1` group and your test user are visible under Directory Sync in WorkOS.

> If the group doesn't show up, stop here and tell me — SSO working but SCIM empty is the
> single most common failure, and everything downstream depends on this.

---

## Step 5 — Map the group into a token claim (the contract Phase 2 expects) ⭐
**🟦 [WorkOS]**
The APIM policy (`pol-group-workos.xml.tftpl`) reads group membership from a specific claim
in a specific shape. Configure WorkOS to emit exactly that.

1. Go to **Authentication** → **Sessions / JWT Template** (or **Roles**, depending on your
   WorkOS plan — look for where you can add a **custom claim** to the access token).
2. Add a claim:
   - **claim name:** `groups`  *(this is `var.oauth_groups_claim` — if you must use a
     different name, tell me and I'll change the Terraform var to match)*
   - **value:** a JSON **array of the logical names** in `var.security_groups`:
     `["UG1"]`, `["UG1","UG3"]`, etc.
3. ⚠️ The value must be `UG1` — **not** the Entra display name `mcpwv-UG1`, and **not** the
   group GUID. If SCIM brought the group in as `mcpwv-UG1` (likely — Entra syncs display
   names), add a mapping/transform in WorkOS so the emitted value is `UG1`. Alternatively,
   set `var.security_groups` to whatever WorkOS emits — the two just have to match.
4. If you can *only* get GUIDs into the claim, that's fine — I keep `GROUP_MAP` set instead
   of clearing it (design §6). Just tell me; it's a one-line change on my side.

---

## Step 6 — Enable MCP client registration
**🟦 [WorkOS]**
- **AuthKit** (or **Connect**) → **Configuration** → enable **Dynamic Client Registration**
  (and **Client ID Metadata Document** if offered). This is what lets Claude self-register
  as an OAuth client with no manual app setup.

---

## Step 7 — Capture the issuer, audience, JWKS
**🟦 [WorkOS]** (via your browser)
- Open `https://<your-tenant>.authkit.app/.well-known/openid-configuration`
  (WorkOS shows your AuthKit domain under AuthKit → Configuration). Record:
  - `issuer` → **`workos_issuer`**
  - `jwks_uri` — Terraform derives this from the issuer, just confirm it's present
  - the **audience** WorkOS mints for your MCP resource → **`workos_audience`**

---

## Step 8 — ⭐ Capture a decoded token (the value that unblocks Phase 2)
1. Log in **once** as the `UG1` test user to get a real access token. Easiest options:
   - **🟦 [WorkOS]** the token playground / test login in the dashboard, **or**
   - run `claude mcp add` / MCP Inspector against a throwaway resource and complete the
     browser login.
2. Paste the **access token** into https://jwt.ms and copy the decoded **payload** back to
   me. I specifically need to see:
   - `iss`, `aud`, `exp`
   - **which claim holds the group** (`groups`? `roles`? `org`?) and **its shape**
     (array of names like `["UG1"]`? GUIDs? slugs?)

That payload tells me exactly how to write the Phase 2 `validate-jwt` + 403 check and
whether `GROUP_MAP` must be cleared (design §6). **Do not paste real production tokens** —
a staging test user's token is enough, and it expires.

### ✅ Answered (2026-07-21) — real decoded token from staging

A real access token (obtained by exchanging a code from `stpauljackson3@gmail.com`,
member of `UG1`, through `POST https://api.workos.com/user_management/authenticate`)
decoded to:

```json
{
  "iss": "https://api.workos.com/user_management/client_01KXZMS2QY4K34QXKFZ2716G2W",
  "sub": "user_01KY20W9NZYVBKFCQ7FG6KJBJS",
  "org_id": "org_01KXZPV0GTP6FK6MFGQ8G9DGZZ",
  "role": "org-ug1",
  "roles": ["org-ug1"],
  "permissions": [],
  "exp": 1784631595,
  "iat": 1784631295
}
```

**Confirmed claim contract:**
- The group/role claim is **`role`** — a **single string** (the role *slug*, not the
  logical group name) — **not** a `groups` array. `roles` (plural, array) also present —
  supports multiple roles per membership, union of permissions.
- Role slugs are auto-generated from the custom Role name: role named `UG1` → slug
  `org-ug1`. **Slug ≠ group name** (`org-ug1` ≠ `UG1`) — the policy must account for
  this (either check for `org-<lowercase-group-name>` or use whatever exact slug WorkOS
  assigned to each of the 4 roles you created).
- `org_id`/`role`/`roles` only appear once the user has an actual **Organization
  Membership** (separate from Directory Sync membership) with a role assigned. This is
  normally created via JIT provisioning on first real SSO login; in this POC it required
  a manual `POST /user_management/organization_memberships` API call — worth testing
  whether a real Claude-driven first login triggers this automatically, since Directory
  Sync membership + Role mapping alone did **not** produce it.
- No `aud` (audience) claim — set via **Connect → Configuration → MCP resource
  indicators**, deferred until first deploy (needs the real APIM gateway URL).

**⚠️ Open assumption, not yet deploy-verified:** this token came through WorkOS's
Management API shortcut (`/user_management/authenticate`, using the `sk_...` server
key), not the standard OIDC `/oauth2/token` + PKCE flow a real MCP client uses via DCR.
Its `iss` literally embeds this one static `client_id`
(`https://api.workos.com/user_management/client_01KXZMS2QY4K34QXKFZ2716G2W`), which
can't be true for every dynamically-registered DCR client (each gets its own
`client_id`) without breaking standard issuer validation. The safer bet: keep
`workos_issuer` = the AuthKit domain from the `.well-known/openid-configuration`
discovery doc (`https://spirited-flight-80-staging.authkit.app`), which is what a
standards-compliant OIDC client (and APIM's `openid-config`-based `validate-jwt`)
should actually check against. **Verify this for real** the first time Claude
completes a genuine DCR + PKCE login against the deployed endpoint — if the real `iss`
differs from discovery, that's the moment to revisit.

---

## Step 9 — Hand off
**You:** fill `terraform/terraform.tfvars`:
```hcl
workos_issuer      = "https://<tenant>.authkit.app"
workos_audience    = "<your MCP resource audience>"
oauth_groups_claim = "<the claim from step 5/8>"
```
`terraform plan` will now show the `/.well-known/oauth-protected-resource` endpoint.

**Then send me** the Step 8 payload and I'll finish Phase 2 (the per-group WorkOS
validation) — no more Entra/WorkOS UI work needed from you after that.

---

## Quick reference — who does what, where

| # | Step | 🟦 WorkOS | 🟥 Entra |
|---|------|:--------:|:-------:|
| 1 | Environment + API keys | ✅ | |
| 2 | Create Organization | ✅ | |
| 3 | SSO connection | ✅ (show values, paste cert) | ✅ (Enterprise App, SAML, assign user) |
| 4 | SCIM directory sync ⭐ | ✅ (show endpoint+token) | ✅ (Provisioning, assign user+group) |
| 5 | Group → `groups` claim ⭐ | ✅ | |
| 6 | Dynamic Client Registration | ✅ | |
| 7 | Issuer / audience / JWKS | ✅ | |
| 8 | Decoded token ⭐ | ✅ (login) | |
| 9 | Fill tfvars + send me token | ✅ (values) | |
