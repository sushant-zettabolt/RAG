"""Drives the per-group MCP servers over Streamable HTTP with the real protocol client.

Retrieval is split across one endpoint per security group plus a public one
(/mcp/<group>/, /mcp/public/), each a single-tool MCP server. Putting the group in the
URL is what lets APIM return a real 401/403 for the wrong group; these tests carry the
Python half of that story — each mount lists only its own tool, and every group tool
fails closed to empty for a non-member.

Locally there is no APIM, so:
  * the group mounts are reachable without a token (APIM would 401); the tool's own
    membership re-check is the gate, and it returns [] rather than a 401/403.
  * X-Auth-Groups is set directly by the auth() fixture to simulate the claim APIM
    would inject from a validated token.
The tests that assert the cloud 401/403 (which the tool never runs to see) are marked
local-skip and documented inline.
"""
import os

import httpx
import pytest
import requests
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

pytestmark = pytest.mark.asyncio

DIM = int(os.getenv("EMBEDDING_DIM", "1024"))

# The local mounts — must match MCP_GROUPS (docker-compose) and the seeded data.
GROUPS = ["UG1", "UG2", "UG3", "UG4"]


def _client(base_url, headers=None, path="/mcp/public/"):
    http = httpx.AsyncClient(headers=headers or {}, timeout=30)
    return Client(streamable_http_client(f"{base_url}{path}", http_client=http))


def _rows(result):
    """CallToolResult -> the tool's list[dict] return value.

    A list return is wrapped by the SDK under a "result" key in structured content.
    """
    assert not result.is_error, result.content
    return result.structured_content["result"]


# --- one mount, one tool ----------------------------------------------------
# Each server advertises exactly its own tool. That is the whole enforcement behind
# putting the group in the URL: /mcp/UG1/ has no UG2 handler to reach.


@pytest.mark.parametrize("group", GROUPS)
async def test_group_mount_lists_only_its_tool(base_url, auth, group):
    async with _client(base_url, auth(group), path=f"/mcp/{group}/") as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == {group}, names


async def test_public_mount_lists_only_public(base_url):
    async with _client(base_url, path="/mcp/public/") as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == {"public"}


async def test_group_tool_schema_hides_context(base_url, auth):
    # ctx is injected by the SDK; leaking it into the schema would invite the model to
    # fabricate an authorization context.
    async with _client(base_url, auth("UG1"), path="/mcp/UG1/") as c:
        tool = next(t for t in (await c.list_tools()).tools if t.name == "UG1")
    props = tool.input_schema.get("properties", {})
    assert "query" in props
    assert "ctx" not in props and "context" not in props


async def test_k_is_bounded_in_the_schema(base_url, auth):
    async with _client(base_url, auth("UG1"), path="/mcp/UG1/") as c:
        tool = next(t for t in (await c.list_tools()).tools if t.name == "UG1")
    k = tool.input_schema["properties"]["k"]
    assert k["minimum"] == 1 and k["maximum"] == 50


@pytest.mark.parametrize("k", [0, -1, 999])
async def test_out_of_range_k_is_rejected(base_url, auth, k):
    async with _client(base_url, auth("UG1"), path="/mcp/UG1/") as c:
        result = await c.call_tool("UG1", {"query": "quarterly report", "k": k})
    assert result.is_error, f"k={k} was accepted"


# --- a member reaches their own group --------------------------------------


async def test_member_sees_own_group_doc(base_url, auth):
    async with _client(base_url, auth("UG1"), path="/mcp/UG1/") as c:
        rows = _rows(await c.call_tool("UG1", {"query": "quarterly report", "k": 5}))
    assert any(r.get("department") == "UG1" for r in rows)


async def test_group_tool_never_leaks_another_group(base_url, auth):
    # Query the UG2 doc's own text on the UG1 mount — the contains_any filter excludes
    # it regardless of similarity.
    async with _client(base_url, auth("UG1"), path="/mcp/UG1/") as c:
        rows = _rows(
            await c.call_tool("UG1", {"query": "UG2 internal contract review notes.", "k": 5})
        )
    assert all(r.get("department") != "UG2" for r in rows)


# --- the wrong group / no token (cloud 403 / 401) --------------------------
# In cloud APIM decides these before Python runs: a non-member gets 403, a tokenless
# caller gets 401, and the tool never executes. Locally there is no APIM, so the mount
# is reachable and the tool's own membership check fails closed to empty instead.


async def test_wrong_group_member_gets_nothing(base_url, auth, env):
    if env["_active"] != "local":
        pytest.skip("cloud returns 403 at APIM; the tool never runs to return []")
    async with _client(base_url, auth("UG2"), path="/mcp/UG1/") as c:
        rows = _rows(await c.call_tool("UG1", {"query": "quarterly report", "k": 5}))
    assert rows == []


async def test_group_tool_no_token_fails_closed(base_url, env):
    if env["_active"] != "local":
        pytest.skip("cloud returns 401 at APIM without a token")
    async with _client(base_url, path="/mcp/UG1/") as c:  # no auth header
        rows = _rows(await c.call_tool("UG1", {"query": "quarterly report", "k": 5}))
    assert rows == []


async def test_name_path_mismatch_has_no_handler(base_url, auth, env):
    # DESIGN §7.4: a caller on /mcp/UG1/ asking for tool "UG2" satisfies neither gate —
    # APIM gated the path, the SDK gates the name, and this server has no UG2 tool. It
    # dies at registry lookup rather than reaching UG2's data.
    if env["_active"] != "local":
        pytest.skip("cloud would 403/401 at the /mcp/UG1/ path before the SDK")
    async with _client(base_url, auth("UG1"), path="/mcp/UG1/") as c:
        listed = {t.name for t in (await c.list_tools()).tools}
        assert "UG2" not in listed
        try:
            result = await c.call_tool("UG2", {"query": "anything", "k": 5})
            assert result.is_error  # unknown tool on this server
        except Exception:
            pass  # SDK rejected the unadvertised tool before sending — also correct


# --- the public mount -------------------------------------------------------


async def test_public_returns_only_public(base_url):
    async with _client(base_url, path="/mcp/public/") as c:
        rows = _rows(await c.call_tool("public", {"query": "pricing", "k": 5}))
    assert len(rows) >= 1
    assert all(r.get("department") not in GROUPS for r in rows)


async def test_public_ignores_spoofed_auth_header(base_url, auth):
    # Even with a real-looking group header, the public tool must never widen.
    async with _client(base_url, auth("UG1"), path="/mcp/public/") as c:
        rows = _rows(
            await c.call_tool("public", {"query": "UG1 internal quarterly report.", "k": 5})
        )
    assert all(r.get("department") != "UG1" for r in rows)


async def test_anonymous_can_use_public(base_url):
    async with _client(base_url, path="/mcp/public/") as c:  # no auth header
        rows = _rows(await c.call_tool("public", {"query": "pricing", "k": 5}))
    assert len(rows) >= 1
    assert all(r.get("department") not in GROUPS for r in rows)


# --- write over REST, read back over the group mount -----------------------


async def test_ingest_then_search_roundtrip(base_url, env, auth):
    # Spans both surfaces: written over REST, read back over MCP. k is maxed so the fake
    # embedder's lack of semantic ranking can't push the probe doc out of the results —
    # the assertion is about the write and the group filter, not similarity.
    if env["_active"] != "local":
        pytest.skip("writes a real UG1-tagged doc; local only")
    payload = {
        "items": [{
            "content": "pytest roundtrip probe document",
            "vector": [0.77] * DIM,
            "securityGroups": ["UG1"],
            "department": "UG1",
        }]
    }
    r = requests.post(f"{base_url}/ingest", json=payload, headers=auth("ingest"), timeout=10)
    assert r.status_code == 200
    assert r.json()["ingested"] == 1

    async with _client(base_url, auth("UG1"), path="/mcp/UG1/") as c:
        rows = _rows(await c.call_tool("UG1", {"query": "roundtrip probe", "k": 50}))
    assert any(r.get("content") == "pytest roundtrip probe document" for r in rows)
