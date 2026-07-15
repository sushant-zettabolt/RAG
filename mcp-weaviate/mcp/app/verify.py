# Smoke test for the local stack: the four REST security checks plus the two MCP
# tools. Exits non-zero on the first failure so `make verify` fails loudly.
import asyncio
import os
import sys

import httpx
import requests
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from embedding import TASK_QUERY, dim, embed_one

MCP = os.getenv("MCP_URL", "http://localhost:8090")
FINANCE = {"X-Auth-Groups": "Finance"}
failures = []


def check(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}{'' if ok else f'  <- {detail}'}")
    if not ok:
        failures.append(label)


def post(path, vector, headers=None):
    r = requests.post(f"{MCP}{path}", json={"vector": vector, "k": 3}, headers=headers or {}, timeout=30)
    r.raise_for_status()
    return r.json()["chunks"]


def rest_checks():
    v = embed_one("product pricing overview", TASK_QUERY)
    pub = post("/public", v)
    check("/public returns only public chunks",
          len(pub) >= 1 and all(c.get("department") not in ("Finance", "Legal") for c in pub), pub)

    fin = post("/retrieve", embed_one("Q3 report", TASK_QUERY), FINANCE)
    check("/retrieve as Finance sees the finance doc",
          any(c.get("department") == "Finance" for c in fin), fin)

    leak = post("/retrieve", embed_one("Legal contract review notes.", TASK_QUERY), FINANCE)
    check("/retrieve as Finance never leaks Legal",
          all(c.get("department") != "Legal" for c in leak), leak)

    none = post("/retrieve", embed_one("Q3 report", TASK_QUERY), {})
    check("/retrieve with no groups is empty (fail closed)", none == [], none)


async def mcp_checks():
    def client(headers):
        return Client(streamable_http_client(f"{MCP}/mcp/", http_client=httpx.AsyncClient(headers=headers, timeout=30)))

    async with client(FINANCE) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        check("MCP lists both search tools",
              {"search_documents", "search_public_documents"} <= names, names)

        r = await c.call_tool("search_documents", {"query": "Q3 report", "k": 3})
        rows = r.structured_content["result"]
        check("MCP search_documents as Finance sees the finance doc",
              any(x.get("department") == "Finance" for x in rows), rows)

        r = await c.call_tool("search_public_documents", {"query": "Finance Q3 internal report.", "k": 3})
        rows = r.structured_content["result"]
        check("MCP search_public_documents ignores a spoofed group header",
              all(x.get("department") != "Finance" for x in rows), rows)

    async with client({}) as c:
        r = await c.call_tool("search_documents", {"query": "Q3 report", "k": 3})
        rows = r.structured_content["result"]
        check("MCP search_documents with no groups is empty (fail closed)", rows == [], rows)


print(f"provider={os.getenv('EMBEDDING_PROVIDER', 'jina')} dim={dim()}\n")
rest_checks()
asyncio.run(mcp_checks())

if failures:
    print(f"\n{len(failures)} check(s) failed")
    sys.exit(1)
print("\nall checks passed")
