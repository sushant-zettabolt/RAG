import os
from typing import Callable

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.transport_security import TransportSecuritySettings
from weaviate.classes.query import Filter

from auth import resolve_groups
from embedding import TASK_QUERY, embed_one
from weaviate_client import COLLECTION

mcp = MCPServer("weaviate-retrieval")

_get_client: Callable = lambda: None


def set_client_provider(fn: Callable) -> None:
    global _get_client
    _get_client = fn


def transport_security() -> TransportSecuritySettings:
    # The SDK rejects non-localhost Host headers by default, which blocks every
    # request once this runs in a container behind APIM. MCP_ALLOWED_HOSTS pins the
    # accepted hosts; unset means the ingress in front of us is the only gate.
    hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if hosts:
        return TransportSecuritySettings(allowed_hosts=hosts)
    return TransportSecuritySettings(enable_dns_rebinding_protection=False)


def _groups(ctx: Context) -> list[str]:
    # Same resolution as REST /retrieve — the two front doors must agree on who the
    # caller is, or the MCP surface becomes a way around the REST rules.
    headers = ctx.headers or {}
    return resolve_groups(headers.get("x-auth-groups", ""))


@mcp.tool()
def search_documents(query: str, ctx: Context, k: int = 5) -> list[dict]:
    """Search internal document chunks the caller is authorized to read.

    Use this when answering a question that depends on internal company documents
    (reports, contracts, policies). Results are restricted to the caller's security
    groups; chunks they cannot read are never returned.
    """
    groups = _groups(ctx)
    if not groups:
        return []  # FAIL CLOSED: no authorization context => nothing
    coll = _get_client().collections.get(COLLECTION)
    res = coll.query.near_vector(
        near_vector=embed_one(query, TASK_QUERY),
        limit=k,
        filters=Filter.by_property("securityGroups").contains_any(groups),
        return_properties=["content", "department", "projects", "sensitivityLabel"],
    )
    return [dict(o.properties) for o in res.objects]


@mcp.tool()
def search_public_documents(query: str, k: int = 5) -> list[dict]:
    """Search only publicly-readable document chunks.

    Use this for questions that need no authorization context, or when the caller is
    anonymous. Never returns internal content, regardless of who is asking.
    """
    coll = _get_client().collections.get(COLLECTION)
    res = coll.query.near_vector(
        near_vector=embed_one(query, TASK_QUERY),
        limit=k,
        filters=Filter.by_property("isPublic").equal(True),  # hard-coded, fail closed
        return_properties=["content", "department"],
    )
    return [dict(o.properties) for o in res.objects]
