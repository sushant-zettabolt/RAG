import os
from contextlib import asynccontextmanager
from typing import Optional
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
from weaviate.classes.query import Filter
from weaviate_client import connect_with_retry, ensure_schema, COLLECTION
from auth import group_map, resolve_groups
import mcp_server

_client = None


@asynccontextmanager
async def _lifespan(app: FastAPI):
    global _client
    group_map()  # fail fast on a malformed GROUP_MAP instead of 500ing every request
    _client = connect_with_retry()
    ensure_schema(_client)
    # Mounting the MCP app bypasses its own lifespan, so its session manager must be
    # entered here or the first /mcp request raises "Task group is not initialized".
    async with mcp_server.mcp.session_manager.run():
        yield
    if _client:
        _client.close()


app = FastAPI(title="MCP Weaviate Retrieval Service", lifespan=_lifespan)

mcp_server.set_client_provider(lambda: _client)
app.mount(
    "/mcp",
    mcp_server.mcp.streamable_http_app(
        streamable_http_path="/",
        transport_security=mcp_server.transport_security(),
    ),
)

class RetrieveReq(BaseModel):
    vector: list[float]
    k: int = 5

class IngestItem(BaseModel):
    content: str
    vector: list[float]
    department: str = ""
    securityGroups: list[str] = []
    projects: list[str] = []
    sensitivityLabel: str = "internal"
    isPublic: bool = False

class IngestReq(BaseModel):
    items: list[IngestItem]

@app.get("/health")
def health():
    return {"status": "ok", "weaviate_ready": bool(_client and _client.is_ready())}

@app.post("/retrieve")
def retrieve(req: RetrieveReq, x_auth_groups: Optional[str] = Header(default="")):
    # In cloud, APIM validates the JWT and injects X-Auth-Groups as Entra group GUIDs,
    # which GROUP_MAP turns into the names documents are tagged with. Locally there is no
    # APIM and no map, so you set the names yourself.
    groups = resolve_groups(x_auth_groups)
    if not groups:
        return {"chunks": []}  # FAIL CLOSED: no authorization context => nothing
    coll = _client.collections.get(COLLECTION)
    res = coll.query.near_vector(
        near_vector=req.vector, limit=req.k,
        filters=Filter.by_property("securityGroups").contains_any(groups),
        return_properties=["content", "department", "projects", "sensitivityLabel"],
    )
    return {"chunks": [o.properties for o in res.objects]}

@app.post("/public")
def public(req: RetrieveReq):
    # UNAUTHENTICATED. Force isPublic == true. Ignore all client input except the query.
    coll = _client.collections.get(COLLECTION)
    res = coll.query.near_vector(
        near_vector=req.vector, limit=req.k,
        filters=Filter.by_property("isPublic").equal(True),   # hard-coded, fail closed
        return_properties=["content", "department"],
    )
    return {"chunks": [o.properties for o in res.objects]}

@app.post("/ingest")
def ingest(req: IngestReq, x_ingest_role: Optional[str] = Header(default="")):
    # In cloud, APIM enforces the Ingest.Write role BEFORE reaching here.
    # Locally, optionally simulate the gate with ENFORCE_LOCAL_INGEST_ROLE=true.
    if os.getenv("ENFORCE_LOCAL_INGEST_ROLE", "false").lower() == "true" \
       and "Ingest.Write" not in (x_ingest_role or ""):
        raise HTTPException(status_code=403, detail="Ingest.Write role required")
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
    # fully-failed insert (e.g. wrong vector length) still reports success.
    failed = coll.batch.failed_objects
    if failed:
        raise HTTPException(
            status_code=422,
            detail=f"{len(failed)} of {len(req.items)} objects failed: {failed[0].message}",
        )
    return {"ingested": len(req.items)}
