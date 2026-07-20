"""Hosts the MCP endpoints and REST /ingest + /health.

Retrieval is MCP-only, but split across one endpoint per security group plus a public
one (/mcp/<group>/, /mcp/public/). Each is its own single-tool MCP server, so the group
being addressed lives in the URL where APIM can gate it — that is what lets the gateway
return a real 401/403 for the wrong group. See DESIGN-per-group-tools.md §2. Ingest and
health stay REST — ingest takes pre-computed vectors and is gated on the Ingest.Write
role at APIM; health is an internal probe.
"""
import os
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

import mcp_server
from auth import group_map
from embedding import dim, validate_config
from weaviate_client import COLLECTION, connect_with_retry, ensure_schema

_client = None
# One single-tool MCP server per group + a public one, built once from MCP_GROUPS.
_servers = mcp_server.build_servers()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    global _client
    # Fail the boot rather than every request: a malformed GROUP_MAP or an
    # unusable embedding config would otherwise look healthy until first use.
    group_map()
    validate_config()
    _client = connect_with_retry()
    try:
        ensure_schema(_client)
        # Mounting an MCP app bypasses its own lifespan, so each server's session
        # manager must be entered here or its first request raises "Task group is not
        # initialized". N mounts -> N managers, unwound in reverse by the stack.
        async with AsyncExitStack() as stack:
            for srv in _servers.values():
                await stack.enter_async_context(srv.session_manager.run())
            yield
    finally:
        _client.close()


app = FastAPI(title="MCP Weaviate Retrieval Service", lifespan=_lifespan)

mcp_server.set_client_provider(lambda: _client)
# One mount per server: /mcp/public/, /mcp/<group>/. The path segment is the group APIM
# gates on, so a member of one group cannot reach another group's mount with a 200.
for _name, _srv in _servers.items():
    app.mount(
        f"/mcp/{_name}",
        _srv.streamable_http_app(
            streamable_http_path="/",
            transport_security=mcp_server.transport_security(),
        ),
    )


class IngestItem(BaseModel):
    content: str
    vector: list[float]
    department: str = ""
    securityGroups: list[str] = []
    projects: list[str] = []
    sensitivityLabel: str = "internal"
    isPublic: bool = False


class IngestReq(BaseModel):
    items: list[IngestItem] = Field(min_length=1, max_length=500)


@app.get("/health")
def health():
    return {"status": "ok", "weaviate_ready": bool(_client and _client.is_ready())}


@app.post("/ingest")
def ingest(req: IngestReq, x_ingest_role: Optional[str] = Header(default="")):
    # In cloud, APIM enforces the Ingest.Write role BEFORE reaching here.
    # Locally, optionally simulate the gate with ENFORCE_LOCAL_INGEST_ROLE=true.
    if os.getenv("ENFORCE_LOCAL_INGEST_ROLE", "false").lower() == "true" \
       and "Ingest.Write" not in (x_ingest_role or ""):
        raise HTTPException(status_code=403, detail="Ingest.Write role required")

    # Callers embed their own passages, so a client using a different model or width
    # than the MCP tools query with would poison retrieval. Length is the part we can
    # actually check; the model still has to match EMBEDDING_MODEL to be useful.
    want = dim()
    bad = [i for i, it in enumerate(req.items) if len(it.vector) != want]
    if bad:
        raise HTTPException(
            status_code=422,
            detail=f"items {bad[:5]} have vectors of the wrong length; expected {want}",
        )

    coll = _client.collections.get(COLLECTION)
    with coll.batch.dynamic() as batch:
        for it in req.items:
            batch.add_object(
                properties={
                    "content": it.content, "department": it.department,
                    "securityGroups": it.securityGroups, "projects": it.projects,
                    "sensitivityLabel": it.sensitivityLabel,
                    "isPublic": bool(it.isPublic),   # default NOT public
                },
                vector=it.vector,
            )
    # The batch collects per-object errors instead of raising, so without this a
    # fully-failed insert still reports success.
    failed = coll.batch.failed_objects
    if failed:
        raise HTTPException(
            status_code=422,
            detail=f"{len(failed)} of {len(req.items)} objects failed: {failed[0].message}",
        )
    return {"ingested": len(req.items)}
