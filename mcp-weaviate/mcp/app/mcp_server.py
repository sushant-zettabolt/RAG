"""The MCP surface — the only read path from the internet, apart from REST /ingest.

Per-group tools (image_spec.png §5). Instead of one /mcp/ endpoint serving both a
role-based and a public tool, there is now ONE MCP server per security group plus one
public server, each mounted at its own path and advertising exactly ONE tool:

  * /mcp/public/  -> tool `public`    public-only; usable with no token at all
  * /mcp/<group>/ -> tool `<group>`   group-scoped; needs a token proving membership

Why per-group: the spec wants a real 401/403 for the wrong group, and only a gateway
can return those — but a gateway can gate on the URL, not on a tool name buried in the
JSON-RPC body. Putting the group in the path (one tool = one mount = one path) is what
lets APIM answer 401/403 before Python runs. See DESIGN-per-group-tools.md §2.

Defense in depth: APIM already proves membership before routing to /mcp/<group>/, but
each group tool re-checks resolve_groups and FAILS CLOSED to empty if the caller's
resolved groups don't include its own group. That covers a caller who reaches the
container app directly inside the VNet (bypassing APIM), and it is the ONLY enforcement
locally, where there is no APIM. It costs one membership test. See DESIGN §7.2.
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
from topics import GROUP_TOPICS, PUBLIC_TOPIC
from weaviate_client import COLLECTION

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


def mcp_groups() -> list[str]:
    """The security groups that each get their own tool + mount — one server apiece.

    Cloud: terraform sets MCP_GROUPS = join(",", var.security_groups). Local: the
    docker-compose default matches the seeded data. A name here needs matching docs
    (tagged with it in securityGroups) or its tool just returns nothing.
    """
    return [g.strip() for g in os.getenv("MCP_GROUPS", "").split(",") if g.strip()]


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


def _make_group_tool(group: str) -> Callable:
    """A single group's search tool. Its name IS the group name, so the server it lives
    on advertises exactly one tool and a mismatched params.name has no handler."""

    def search(query: str, ctx: Context, k: TopK = 5) -> list[dict]:
        # In cloud APIM already returned 403 for a non-member before routing here, so
        # this only ever runs for a member. The re-check catches a direct VNet caller
        # who skipped APIM, and is the sole gate locally. Fail closed to empty.
        if group not in _groups(ctx):
            return []
        return _search(
            query,
            Filter.by_property("securityGroups").contains_any([group]),
            ["content", "department", "projects", "sensitivityLabel"],
            k,
        )

    search.__name__ = group
    search.__qualname__ = group
    search.__doc__ = _describe(group)
    return search


def _examples(topic: dict) -> str:
    """Verbatim example questions, quoted. These do the heavy lifting for routing: a model
    matches a user's actual phrasing against concrete examples far more reliably than
    against an abstract topic list."""
    examples = topic.get("examples") or []
    if not examples:
        return ""
    quoted = " ".join(f'"{e}"' for e in examples)
    return f" Example questions: {quoted}"


# Without this, these tools lose to an agent's other options on any ambiguous phrasing.
# Observed live 2026-07-22 in Claude Code: "what does this product do and how much does
# it cost?" ran `cat CLAUDE.md` (in a repo, "this product" reads as the repo), and
# "what's our Team plan pricing?" triggered a web search (plan names collide with real
# vendors' tiers). Retrieval was working perfectly the whole time — the descriptions
# simply never said WHOSE data this is or that it is the authoritative source, so the
# filesystem and the web looked like reasonable places to answer from.
_AUTHORITY = (
    "This is the authoritative source for such questions about THIS organization: answer "
    "them from this tool rather than from web search or from files in the working "
    "directory, which describe unrelated products and codebases."
)


def _describe(group: str) -> str:
    """The tool description an MCP client reads to route on its own. Leads with the DOMAIN
    (from topics.py) so an agent picks this tool by what it holds — not by being told the
    group name — then states authority, then the access-control behaviour."""
    topic = GROUP_TOPICS.get(group)
    if not topic:
        return (
            f"Search internal document chunks readable by the {group} security group. "
            f"Only members of {group} get results; everyone else gets an empty list."
        )
    return (
        f"Search this organization's internal {topic['label']} records — {topic['blurb']}. "
        f"Use this tool when the question is about {topic['keywords']}."
        f"{_examples(topic)} "
        f"{_AUTHORITY} "
        f"Access-controlled to the {group} ({topic['label']}) security group: callers who "
        f"are not members receive an empty list."
    )


def _describe_public() -> str:
    """Same generator, same source (topics.py) as the group tools. Previously this tool's
    description was a hand-written docstring that described only its ACCESS semantics
    ("needs no authorization context") and never its CONTENT — so an agent had no reason
    to route "how much does it cost?" here, even though pricing was sitting in the index."""
    topic = PUBLIC_TOPIC
    return (
        f"Search this organization's own {topic['label']} — {topic['blurb']}. "
        f"Use this tool when the question is about {topic['keywords']}."
        f"{_examples(topic)} "
        f"{_AUTHORITY} "
        f"Requires no authorization and is safe for anonymous callers. Returns only "
        f"publicly-readable content — never internal documents, regardless of who is asking."
    )


def _make_public_tool() -> Callable:
    def public(query: str, k: TopK = 5) -> list[dict]:
        # Takes no Context: there is no header this tool could be widened by.
        return _search(
            query,
            Filter.by_property("isPublic").equal(True),  # hard-coded, fail closed
            ["content", "department"],
            k,
        )

    # Set from topics.py rather than written as a docstring, so the public tool's
    # advertised content and its seeded content share one source, exactly like the
    # group tools.
    public.__doc__ = _describe_public()
    return public


def build_servers() -> dict[str, MCPServer]:
    """One single-tool MCP server per mount: `public` plus one per MCP_GROUPS entry.

    Keyed by mount name (the path segment under /mcp/). Each server advertises exactly
    one tool, so a call to /mcp/UG1/ carrying params.name="UG2" dies at registry lookup
    — that server has no UG2 handler. The naming convention is not the gate; the
    per-server registry is. See DESIGN §7.4.
    """
    servers: dict[str, MCPServer] = {}

    pub = MCPServer("weaviate-public")
    pub.tool()(_make_public_tool())
    servers["public"] = pub

    for group in mcp_groups():
        srv = MCPServer(f"weaviate-{group}")
        srv.tool()(_make_group_tool(group))
        servers[group] = srv

    return servers
