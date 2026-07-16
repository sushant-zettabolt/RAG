"""Smoke test for the local stack. Exits non-zero on the first failure.

Retrieval is MCP-only, so every read check drives the real protocol client against
one of the two transports: /mcp/ (authenticated) and /mcp-public/ (anonymous).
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
FINANCE = {"X-Auth-Groups": "Finance"}
failures = []


def check(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}{'' if ok else f'  <- {detail}'}")
    if not ok:
        failures.append(label)


def client(path, headers=None):
    http = httpx.AsyncClient(headers=headers or {}, timeout=30)
    return Client(streamable_http_client(f"{MCP}{path}", http_client=http))


def rest_checks():
    # Retrieval was removed from REST; if these ever answer again, the RBAC filter has
    # a second home and this suite no longer covers every read path.
    for path in ("/retrieve", "/public"):
        code = requests.post(f"{MCP}{path}", json={"vector": [0.1] * dim(), "k": 3}, timeout=30).status_code
        check(f"REST {path} is gone (retrieval is MCP-only)", code == 404, code)


async def mcp_checks():
    async with client("/mcp/", FINANCE) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        check("MCP /mcp/ lists both search tools",
              {"search_documents", "search_public_documents"} <= names, names)

        r = await c.call_tool("search_documents", {"query": "Q3 report", "k": 3})
        rows = r.structured_content["result"]
        check("MCP search_documents as Finance sees the finance doc",
              any(x.get("department") == "Finance" for x in rows), rows)

        r = await c.call_tool("search_documents", {"query": "Legal contract review notes.", "k": 3})
        rows = r.structured_content["result"]
        check("MCP search_documents as Finance never leaks Legal",
              all(x.get("department") != "Legal" for x in rows), rows)

        r = await c.call_tool("search_public_documents", {"query": "Finance Q3 internal report.", "k": 3})
        rows = r.structured_content["result"]
        check("MCP search_public_documents ignores a spoofed group header",
              all(x.get("department") != "Finance" for x in rows), rows)

    async with client("/mcp/") as c:
        r = await c.call_tool("search_documents", {"query": "Q3 report", "k": 3})
        rows = r.structured_content["result"]
        check("MCP search_documents with no groups is empty (fail closed)", rows == [], rows)


async def public_transport_checks():
    # The anonymous transport must not carry the authorized tool at all, even when the
    # caller sends a group header APIM would have stripped.
    async with client("/mcp-public/", FINANCE) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        check("MCP /mcp-public/ exposes only the public tool",
              names == {"search_public_documents"}, names)

        r = await c.call_tool("search_public_documents", {"query": "product pricing overview", "k": 3})
        rows = r.structured_content["result"]
        check("MCP /mcp-public/ returns only public chunks",
              len(rows) >= 1 and all(x.get("department") not in ("Finance", "Legal") for x in rows), rows)

        r = await c.call_tool("search_documents", {"query": "Q3 report", "k": 3})
        check("MCP /mcp-public/ refuses search_documents", r.is_error, r.content)


print(f"provider={provider()} dim={dim()}\n")
rest_checks()
asyncio.run(mcp_checks())
asyncio.run(public_transport_checks())

if failures:
    print(f"\n{len(failures)} check(s) failed")
    sys.exit(1)
print("\nall checks passed")
