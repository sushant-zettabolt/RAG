# Inserts sample docs via the running MCP service. Vectors come from the configured
# embedding provider (EMBEDDING_PROVIDER=fake needs no key or network), so seeded
# passages and tool queries always share one dimensionality.
import os, requests
from embedding import TASK_PASSAGE, embed

MCP = os.getenv("MCP_URL", "http://localhost:8090")
# One doc per group so every /mcp/<group>/ mount has something to return. department is
# set to the group name so tests can assert a mount returns its own group and no other.
docs = [
    {"content": "Public product overview and pricing.",
     "isPublic": True, "department": "Marketing", "sensitivityLabel": "public"},
    {"content": "UG1 internal quarterly report.", "securityGroups": ["UG1"], "department": "UG1"},
    {"content": "UG2 internal contract review notes.", "securityGroups": ["UG2"], "department": "UG2"},
    {"content": "UG3 internal roadmap.", "securityGroups": ["UG3"], "department": "UG3"},
    {"content": "UG4 internal incident postmortem.", "securityGroups": ["UG4"], "department": "UG4"},
]
vectors = embed([d["content"] for d in docs], TASK_PASSAGE)
items = [{**d, "vector": v} for d, v in zip(docs, vectors)]

r = requests.post(f"{MCP}/ingest", json={"items": items}, timeout=60)
r.raise_for_status()
print("seed:", r.status_code, r.json())
