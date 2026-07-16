"""The MCP surface — the only way in from the internet, apart from REST /ingest.

Two servers, not one. APIM validates a JWT on /mcp/ and injects X-Auth-Groups; it
routes /mcp-public/ anonymously and strips that header. Splitting them means the
anonymous transport does not carry search_documents at all: an unauthenticated
caller cannot call it, and never even sees it in tools/list. The fail-closed check
inside the tool stays as a second line of defence, not the only one.
"""
import os
from typing import Annotated, Callable

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from weaviate.classes.query import Filter

from auth import resolve_groups
from embedding import TASK_QUERY, embed_one
from weaviate_client import COLLECTION

mcp = MCPServer("weaviate-retrieval")  # authenticated: mounted at /mcp
mcp_public = MCPServer("weaviate-retrieval-public")  # anonymous: mounted at /mcp-public

# Bounded so a client can't turn one call into a whole-collection scan. Advertised in
# the tool schema, so a model sees the ceiling rather than discovering it as an error.
TopK = Annotated[int, Field(ge=1, le=50)]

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
    # X-Auth-Groups is injected by APIM from a validated token and carries Entra group
    # object IDs; resolve_groups maps them to the names documents are tagged with and
    # drops anything unmapped.
    headers = ctx.headers or {}
    return resolve_groups(headers.get("x-auth-groups", ""))


def _search(query: str, filters, properties: list[str], k: int) -> list[dict]:
    res = _get_client().collections.get(COLLECTION).query.near_vector(
        near_vector=embed_one(query, TASK_QUERY),
        limit=k,
        filters=filters,
        return_properties=properties,
    )
    return [dict(o.properties) for o in res.objects]


def search_documents(query: str, ctx: Context, k: TopK = 5) -> list[dict]:
    """Search internal document chunks the caller is authorized to read.

    Use this when answering a question that depends on internal company documents
    (reports, contracts, policies). Results are restricted to the caller's security
    groups; chunks they cannot read are never returned.
    """
    groups = _groups(ctx)
    if not groups:
        return []  # FAIL CLOSED: no authorization context => nothing
    return _search(
        query,
        Filter.by_property("securityGroups").contains_any(groups),
        ["content", "department", "projects", "sensitivityLabel"],
        k,
    )


def search_public_documents(query: str, k: TopK = 5) -> list[dict]:
    """Search only publicly-readable document chunks.

    Use this for questions that need no authorization context, or when the caller is
    anonymous. Never returns internal content, regardless of who is asking.
    """
    # Takes no Context: there is no header this tool could be widened by.
    return _search(
        query,
        Filter.by_property("isPublic").equal(True),  # hard-coded, fail closed
        ["content", "department"],
        k,
    )


# Registered explicitly rather than by decorator so the one security-critical fact —
# which tools each transport exposes — is visible in a single place.
mcp.tool()(search_documents)
mcp.tool()(search_public_documents)
mcp_public.tool()(search_public_documents)
