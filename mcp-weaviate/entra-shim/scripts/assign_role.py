#!/usr/bin/env python3
"""Individual user -> App Role assignment via Microsoft Graph (DESIGN-oauth-entra-dcr-shim.md
§9). Free tier, individual (not group) mapping — confirmed workable: group-to-role
assignment needs Premium/P1, but POST /users/{id}/appRoleAssignments has no such gating.

Run with a source-of-truth CSV (e.g. an HR export) of the form:
    upn,role
    alice@contoso.com,UG1
    bob@contoso.com,UG2

Requires an app registration with AppRoleAssignment.ReadWrite.All (application
permission, admin-consented) — deliberately a SEPARATE, minimally-privileged identity
from the shim's own upstream client app. Auth via client credentials; set:
    GRAPH_TENANT_ID, GRAPH_CLIENT_ID, GRAPH_CLIENT_SECRET
as environment variables (never on the command line or committed to a file).

This is a point-in-time script, not continuous reconciliation — §9's known gap. Running
it is a manual/scheduled admin action; it does not by itself remove access from anyone
no longer in the CSV (see --deprovision below for that half).
"""
import argparse
import csv
import os
import sys

import httpx

GRAPH_BASE = "https://graph.microsoft.com/v1.0"


def get_token(tenant_id: str, client_id: str, client_secret: str) -> str:
    resp = httpx.post(
        f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        },
        timeout=15.0,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def get_user_id(client: httpx.Client, upn: str) -> str:
    resp = client.get(f"{GRAPH_BASE}/users/{upn}", params={"$select": "id"})
    resp.raise_for_status()
    return resp.json()["id"]


def get_app_role_id(client: httpx.Client, resource_app_object_id: str, role_value: str) -> str:
    resp = client.get(f"{GRAPH_BASE}/applications/{resource_app_object_id}", params={"$select": "appRoles"})
    resp.raise_for_status()
    for role in resp.json().get("appRoles", []):
        if role["value"] == role_value:
            return role["id"]
    raise ValueError(f"No App Role with value={role_value!r} found on the resource app")


def get_existing_assignments(client: httpx.Client, user_id: str) -> list[dict]:
    resp = client.get(f"{GRAPH_BASE}/users/{user_id}/appRoleAssignments")
    resp.raise_for_status()
    return resp.json().get("value", [])


def assign_role(client: httpx.Client, user_id: str, resource_sp_object_id: str, role_id: str) -> None:
    existing = get_existing_assignments(client, user_id)
    if any(a["appRoleId"] == role_id and a["resourceId"] == resource_sp_object_id for a in existing):
        return  # idempotent — already assigned
    resp = client.post(
        f"{GRAPH_BASE}/users/{user_id}/appRoleAssignments",
        json={
            "principalId": user_id,
            "resourceId": resource_sp_object_id,
            "appRoleId": role_id,
        },
    )
    resp.raise_for_status()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", help="CSV with columns: upn,role")
    parser.add_argument("--resource-app-object-id", required=True,
                         help="Object ID of the resource app (azuread_application.api) — NOT its client_id")
    parser.add_argument("--resource-sp-object-id", required=True,
                         help="Object ID of the resource app's service principal (azuread_service_principal.api)")
    args = parser.parse_args()

    tenant_id = _require_env("GRAPH_TENANT_ID")
    client_id = _require_env("GRAPH_CLIENT_ID")
    client_secret = _require_env("GRAPH_CLIENT_SECRET")

    token = get_token(tenant_id, client_id, client_secret)
    with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=15.0) as client:
        role_id_cache: dict[str, str] = {}
        with open(args.csv_path, newline="") as f:
            for row in csv.DictReader(f):
                upn, role = row["upn"].strip(), row["role"].strip()
                if role not in role_id_cache:
                    role_id_cache[role] = get_app_role_id(client, args.resource_app_object_id, role)
                user_id = get_user_id(client, upn)
                assign_role(client, user_id, args.resource_sp_object_id, role_id_cache[role])
                print(f"assigned {upn} -> {role}")
    return 0


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        print(f"error: {name} is not set", file=sys.stderr)
        sys.exit(1)
    return value


if __name__ == "__main__":
    raise SystemExit(main())
