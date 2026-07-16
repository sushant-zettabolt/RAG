"""Drives the MCP server over Streamable HTTP with the real protocol client.

MCP is the only read path from the internet, so these tests carry the whole RBAC
story. One endpoint (/mcp/) serves both tools; the difference between an
authenticated and an anonymous caller is only whether a group header is present,
mirroring APIM making auth optional on this route.
"""
import os

import httpx
import pytest
import requests
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

pytestmark = pytest.mark.asyncio

DIM = int(os.getenv("EMBEDDING_DIM", "1024"))


def _client(base_url, headers=None, path="/mcp/"):
    http = httpx.AsyncClient(headers=headers or {}, timeout=30)
    return Client(streamable_http_client(f"{base_url}{path}", http_client=http))


def _rows(result):
    """CallToolResult -> the tool's list[dict] return value.

    A list return is wrapped by the SDK under a "result" key in structured content.
    """
    assert not result.is_error, result.content
    return result.structured_content["result"]


async def test_tools_are_discoverable(base_url):
    async with _client(base_url) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert {"search_documents", "search_public_documents"} <= names


async def test_tool_schema_hides_context(base_url):
    # ctx is injected by the SDK; leaking it into the schema would invite the model
    # to fabricate an authorization context.
    async with _client(base_url) as c:
        tool = next(t for t in (await c.list_tools()).tools if t.name == "search_documents")
    props = tool.input_schema.get("properties", {})
    assert "query" in props
    assert "ctx" not in props and "context" not in props


async def test_k_is_bounded_in_the_schema(base_url):
    # An unbounded k lets one call scan the collection. The ceiling is advertised so a
    # model sees it rather than discovering it as an error.
    async with _client(base_url) as c:
        tool = next(t for t in (await c.list_tools()).tools if t.name == "search_documents")
    k = tool.input_schema["properties"]["k"]
    assert k["minimum"] == 1 and k["maximum"] == 50


@pytest.mark.parametrize("k", [0, -1, 999])
async def test_out_of_range_k_is_rejected(base_url, auth, k):
    async with _client(base_url, auth("finance")) as c:
        result = await c.call_tool("search_documents", {"query": "Q3 report", "k": k})
    assert result.is_error, f"k={k} was accepted"


async def test_search_finance_sees_finance_doc(base_url, auth):
    async with _client(base_url, auth("finance")) as c:
        rows = _rows(await c.call_tool("search_documents", {"query": "Q3 report", "k": 5}))
    assert any(r.get("department") == "Finance" for r in rows)


async def test_search_finance_does_not_leak_legal(base_url, auth):
    # Query the Legal doc's own text while authorized only for Finance — the
    # where-filter must exclude it regardless of similarity.
    async with _client(base_url, auth("finance")) as c:
        rows = _rows(
            await c.call_tool("search_documents", {"query": "Legal contract review notes.", "k": 5})
        )
    assert all(r.get("department") != "Legal" for r in rows)


async def test_search_no_groups_fails_closed(base_url, auth):
    async with _client(base_url, auth("none")) as c:
        rows = _rows(await c.call_tool("search_documents", {"query": "Q3 report", "k": 5}))
    assert rows == []


async def test_public_search_returns_only_public(base_url):
    async with _client(base_url) as c:
        rows = _rows(await c.call_tool("search_public_documents", {"query": "pricing", "k": 5}))
    assert len(rows) >= 1
    assert all(r.get("department") not in ("Finance", "Legal") for r in rows)


async def test_public_search_ignores_spoofed_auth_header(base_url, auth):
    # Even with a real-looking group header, the public tool must never widen.
    async with _client(base_url, auth("finance")) as c:
        rows = _rows(
            await c.call_tool("search_public_documents", {"query": "Finance Q3 internal report.", "k": 5})
        )
    assert all(r.get("department") != "Finance" for r in rows)


# --- the anonymous caller ----------------------------------------------------
# APIM makes auth optional on /mcp/: a caller with no token reaches the same endpoint
# with X-Auth-Groups stripped. search_documents is visible and callable to them, but
# must fail closed to empty. That fail-closed check is the whole guarantee now, since
# there is no separate transport hiding the tool.


async def test_anonymous_can_use_public_tool(base_url):
    async with _client(base_url) as c:  # no auth header
        rows = _rows(await c.call_tool("search_public_documents", {"query": "pricing", "k": 5}))
    assert len(rows) >= 1
    assert all(r.get("department") not in ("Finance", "Legal") for r in rows)


async def test_anonymous_search_documents_is_empty(base_url):
    async with _client(base_url) as c:  # no auth header
        rows = _rows(await c.call_tool("search_documents", {"query": "Q3 report", "k": 5}))
    assert rows == []


async def test_ingest_then_search_roundtrip(base_url, env, auth):
    # Spans both surfaces: written over REST, read back over MCP. The synthetic group
    # narrows the filter to this one document, so the fake embedder's lack of semantic
    # similarity doesn't matter — the assertion is about the write and the filter.
    if env["_active"] != "local":
        pytest.skip("uses a synthetic security group only meaningful in local header-auth mode")
    payload = {
        "items": [{
            "content": "pytest roundtrip probe document",
            "vector": [0.77] * DIM,
            "securityGroups": ["QA-Test"],
            "department": "QA",
        }]
    }
    r = requests.post(f"{base_url}/ingest", json=payload, headers=auth("ingest"), timeout=10)
    assert r.status_code == 200
    assert r.json()["ingested"] == 1

    async with _client(base_url, {"X-Auth-Groups": "QA-Test"}) as c:
        rows = _rows(await c.call_tool("search_documents", {"query": "roundtrip probe", "k": 3}))
    assert any(r.get("content") == "pytest roundtrip probe document" for r in rows)
