# Inserts sample docs via the running MCP service. Uses toy 8-dim vectors so the
# local stack works without an embedding model. Replace with real embeddings in prod.
import os, requests

MCP = os.getenv("MCP_URL", "http://localhost:8090")
items = [
    {"content": "Public product overview and pricing.", "vector": [0.10]*8,
     "isPublic": True, "department": "Marketing", "sensitivityLabel": "public"},
    {"content": "Finance Q3 internal report.", "vector": [0.20]*8,
     "securityGroups": ["Finance"], "department": "Finance"},
    {"content": "Legal contract review notes.", "vector": [0.30]*8,
     "securityGroups": ["Legal"], "department": "Legal"},
]
r = requests.post(f"{MCP}/ingest", json={"items": items}, timeout=60)
r.raise_for_status()
print("seed:", r.status_code, r.json())
