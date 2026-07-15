# Inserts sample docs via the running MCP service. Vectors come from the configured
# embedding provider (EMBEDDING_PROVIDER=fake needs no key or network), so seeded
# passages and tool queries always share one dimensionality.
import os, requests
from embedding import TASK_PASSAGE, embed

MCP = os.getenv("MCP_URL", "http://localhost:8090")
docs = [
    {"content": "Public product overview and pricing.",
     "isPublic": True, "department": "Marketing", "sensitivityLabel": "public"},
    {"content": "Finance Q3 internal report.",
     "securityGroups": ["Finance"], "department": "Finance"},
    {"content": "Legal contract review notes.",
     "securityGroups": ["Legal"], "department": "Legal"},
]
vectors = embed([d["content"] for d in docs], TASK_PASSAGE)
items = [{**d, "vector": v} for d, v in zip(docs, vectors)]

r = requests.post(f"{MCP}/ingest", json={"items": items}, timeout=60)
r.raise_for_status()
print("seed:", r.status_code, r.json())
