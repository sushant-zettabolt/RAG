"""Drives the MCP server over Streamable HTTP with the real protocol client.

The security assertions mirror tests/test_endpoints.py: the MCP surface must enforce
the same RBAC filter and fail-closed rules as the REST surface, since it is an
alternate front door onto the same Weaviate collection.
"""
import httpx
import pytest
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

pytestmark = pytest.mark.asyncio


def _client(base_url, headers=None):
    url = f"{base_url}/mcp/"
    http = httpx.AsyncClient(headers=headers or {}, timeout=30)
    return Client(streamable_http_client(url, http_client=http))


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
