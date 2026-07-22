#!/usr/bin/env python3
"""Offboarding action: kill every device a user has ever registered
(DESIGN-oauth-entra-dcr-shim.md §6's "instant, all-devices-for-a-user" layer).

Calls POST /admin/revoke-user through APIM's shim-admin-api, authenticated with the
subscription key from `terraform output entra_shim_admin_subscription_key` (sensitive —
retrieve it yourself, this script never prints or stores it).

    export SHIM_ADMIN_SUBSCRIPTION_KEY=$(terraform output -raw entra_shim_admin_subscription_key)
    python3 revoke_user.py --gateway-url https://<apim>.azure-api.net --sub <entra-oid>

`sub` is the user's Entra object ID (oid claim), not their UPN/email — look it up via
`az ad user show --id <upn> --query id -o tsv` if you only have the UPN.

This does NOT touch the user's Entra App Role assignment — pair it with removing that
(portal, or a Graph call) for a complete offboarding; this script only handles the
shim-side device kill switch.
"""
import argparse
import os
import sys

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-url", required=True, help="APIM gateway URL, e.g. https://mcpwv-apim-xxx.azure-api.net")
    parser.add_argument("--sub", required=True, help="The user's Entra object ID (oid claim)")
    args = parser.parse_args()

    key = os.environ.get("SHIM_ADMIN_SUBSCRIPTION_KEY")
    if not key:
        print("error: SHIM_ADMIN_SUBSCRIPTION_KEY is not set", file=sys.stderr)
        return 1

    resp = httpx.post(
        f"{args.gateway_url.rstrip('/')}/shim-admin/admin/revoke-user",
        params={"sub": args.sub},
        headers={"Ocp-Apim-Subscription-Key": key},
        timeout=15.0,
    )
    resp.raise_for_status()
    print(resp.json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
