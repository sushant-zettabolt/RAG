"""Smoke test for the local stack. Exits non-zero on the first failure.

Retrieval is split across one MCP server per group (/mcp/<group>/) plus a public one
(/mcp/public/), so every read check drives the real protocol client against the right
mount: a group mount with the matching group header, and the public mount with no
header (the anonymous path APIM produces by stripping X-Auth-Groups).
"""
import asyncio
import os
import sys

import httpx
import requests
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from embedding import dim, provider

MCP = os.getenv("MCP_URL", "http://localhost:8090")
UG1 = {"X-Auth-Groups": "UG1"}
UG2 = {"X-Auth-Groups": "UG2"}
failures = []


def check(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}{'' if ok else f'  <- {detail}'}")
    if not ok:
        failures.append(label)


def client(path, headers=None):
    http = httpx.AsyncClient(headers=headers or {}, timeout=30)
    return Client(streamable_http_client(f"{MCP}{path}", http_client=http))


def rest_checks():
    # Retrieval is MCP-only; if these ever answer again, the RBAC filter has a second
    # home and this suite no longer covers every read path.
    for path in ("/retrieve", "/public"):
        code = requests.post(f"{MCP}{path}", json={"vector": [0.1] * dim(), "k": 3}, timeout=30).status_code
        check(f"REST {path} is gone (retrieval is MCP-only)", code == 404, code)


async def group_mount_checks():
    async with client("/mcp/UG1/", UG1) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        check("/mcp/UG1/ advertises only the UG1 tool", names == {"UG1"}, names)

        r = await c.call_tool("UG1", {"query": "quarterly report", "k": 3})
        rows = r.structured_content["result"]
        check("UG1 member sees the UG1 doc",
              any(x.get("department") == "UG1" for x in rows), rows)

        r = await c.call_tool("UG1", {"query": "UG2 internal contract review notes.", "k": 3})
        rows = r.structured_content["result"]
        check("UG1 mount never leaks UG2",
              all(x.get("department") != "UG2" for x in rows), rows)

    # Wrong group: locally the tool's own re-check fails closed (in cloud APIM 403s).
    async with client("/mcp/UG1/", UG2) as c:
        r = await c.call_tool("UG1", {"query": "quarterly report", "k": 3})
        rows = r.structured_content["result"]
        check("UG2 member on the UG1 mount gets nothing (403 in cloud)", rows == [], rows)


async def public_mount_checks():
    # No group header — the anonymous path APIM produces by stripping X-Auth-Groups.
    async with client("/mcp/public/") as c:
        names = {t.name for t in (await c.list_tools()).tools}
        check("/mcp/public/ advertises only the public tool", names == {"public"}, names)

        r = await c.call_tool("public", {"query": "product pricing overview", "k": 3})
        rows = r.structured_content["result"]
        check("anonymous public returns only public chunks",
              len(rows) >= 1 and all(not x.get("department", "").startswith("UG") for x in rows), rows)

    # A spoofed group header must not widen the public tool.
    async with client("/mcp/public/", UG1) as c:
        r = await c.call_tool("public", {"query": "UG1 internal quarterly report.", "k": 3})
        rows = r.structured_content["result"]
        check("public ignores a spoofed group header",
              all(x.get("department") != "UG1" for x in rows), rows)


print(f"provider={provider()} dim={dim()}\n")
rest_checks()
asyncio.run(group_mount_checks())
asyncio.run(public_mount_checks())

if failures:
    print(f"\n{len(failures)} check(s) failed")
    sys.exit(1)
print("\nall checks passed")
