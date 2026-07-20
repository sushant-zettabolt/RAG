# WorkOS + Entra setup runbook (the ~30 min only you can do)

This produces the three values Terraform needs (`workos_issuer`, `workos_audience`,
`oauth_groups_claim`) and — most importantly — a **decoded WorkOS token** that pins down
how your Entra group membership arrives. Do this against a WorkOS **staging** environment
first. See `DESIGN-oauth-workos.md` for the why.

## 1. Create a WorkOS account + environment
- Sign up at workos.com, create an environment (Staging).
- Note the **Client ID** and **API key** (Dashboard → API Keys). Keep the API key secret.

## 2. Connect your Entra ID for SSO
- Dashboard → **Organizations** → create one (e.g. "MCP Test").
- Add an **SSO connection** → **Microsoft Entra ID (OIDC or SAML)**. WorkOS shows the
  redirect/ACS URL + entity ID to paste into a new **Entra Enterprise Application**.
- In Entra: create the Enterprise App, paste WorkOS's values, assign a test user.

## 3. Connect **SCIM** (this is what carries group membership)
- Same Organization → **Directory Sync** → **Microsoft Entra ID SCIM**.
- WorkOS gives a **SCIM endpoint URL + bearer token**; paste them into Entra's
  Enterprise App → **Provisioning**. Assign the test user **and a group** (`UG1`).
- Wait for the first sync; confirm the user + group appear under Directory Sync in WorkOS.

> SSO login alone often does **not** carry full group membership — SCIM is the reliable
> path. This step is the whole point.

## 4. Map the group into a token claim — the contract Phase 2 expects
- Dashboard → **Authentication / Sessions → JWT Template** (or Roles).
- Add a custom claim so the token carries group membership in the shape the APIM policy
  checks (`pol-group-workos.xml.tftpl`):
  - **claim name:** `groups` (this is `var.oauth_groups_claim`; change both if you use another)
  - **value:** a JSON **array of the logical names** in `var.security_groups` —
    `["UG1"]`, `["UG1","UG3"]`, etc.
  - ⚠️ **Not** the Entra display name `mcpwv-UG1`, and **not** the group GUID. If SCIM
    brings the groups in as `mcpwv-UG1`, add a mapping/transform so the emitted value is
    `UG1` (or set `security_groups` to whatever WorkOS emits — the two just have to match).
- If you can only get GUIDs into the claim, that's fine too — keep `GROUP_MAP` set instead
  of cleared (design §6) and tell me; it's a one-line change.

## 5. Enable MCP client registration
- Dashboard → **AuthKit / Connect → Configuration** → enable **Dynamic Client
  Registration** (and Client ID Metadata Document if offered). This is what lets Claude
  self-register.

## 6. Capture the issuer, audience, JWKS
- Fetch `https://<your-tenant>.authkit.app/.well-known/openid-configuration` (or the
  issuer WorkOS shows). Record:
  - `issuer` → **`workos_issuer`**
  - `jwks_uri` (Terraform derives it from the issuer)
  - the audience WorkOS mints for your MCP resource → **`workos_audience`**

## 7. ⭐ Capture a decoded token (the value that unblocks Phase 2)
- Easiest: run the MCP Inspector or `claude mcp add` against a throwaway resource, or use
  WorkOS's token playground, to complete one login as the `UG1` test user.
- Paste the **access token** into https://jwt.ms and copy the decoded **payload** back to
  me. I need to see, specifically:
  - `iss`, `aud`, `exp`
  - **which claim holds the group** (`groups`? `roles`? `org`?) and **its shape**
    (array of names like `["UG1"]`? GUIDs? slugs?)

That payload tells me exactly how to write the Phase 2 `validate-jwt` + 403 check and
whether `GROUP_MAP` must be cleared (design §6). **Do not paste real production tokens** —
a staging test user's token is enough, and it expires.

## 8. Then
Fill `terraform.tfvars`:
```hcl
workos_issuer      = "https://<tenant>.authkit.app"
workos_audience    = "<your MCP resource audience>"
oauth_groups_claim = "<the claim from step 4/7>"
```
`terraform plan` will now show the `/.well-known/oauth-protected-resource` endpoint. Send
me the step-7 payload and I'll finish Phase 2 (the per-group WorkOS validation).
