"""The shim's own per-device consent interstitial (DESIGN-oauth-entra-dcr-shim.md §5,
§8). Required separately from Entra's own (now per-user, not per-device) consent — the
MCP spec's Confused Deputy section requires the proxy itself to get consent for each
newly dynamically-registered client before forwarding.

CSRF protection (§8): the "Continue" action is a POST bound to the same server-held
session_key as the rest of the flow (state.py), not a bare GET link — a crafted URL a
victim is tricked into clicking can't complete this by itself, since a POST with the
correct session_key can only be produced by the shim's own page load.
"""
import html


def render_consent_page(session_key: str, client_name: str) -> str:
    safe_key = html.escape(session_key, quote=True)
    safe_name = html.escape(client_name or "a new device", quote=True)
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>Authorize device</title></head>
<body>
  <h1>Authorize this device?</h1>
  <p>"{safe_name}" is requesting access to MCP Weaviate as you. This is a one-time
  confirmation for this device.</p>
  <form method="post" action="/consent">
    <input type="hidden" name="session_key" value="{safe_key}">
    <button type="submit">Continue</button>
  </form>
</body>
</html>"""
