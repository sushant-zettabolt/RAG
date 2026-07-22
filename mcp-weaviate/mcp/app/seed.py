# Inserts sample docs via the running MCP service. Vectors come from the configured
# embedding provider (EMBEDDING_PROVIDER=fake needs no key or network), so seeded
# passages and tool queries always share one dimensionality.
#
# Content and per-group themes come from topics.py, the same source the tool descriptions
# read — so what a group's tool advertises and what it actually returns can't drift. Each
# group gets several on-theme chunks so results look real; department stays the group name
# (UG1..) because verify.py and tests assert a mount returns its own group and no other.
import os, requests
from embedding import TASK_PASSAGE, embed
from topics import GROUP_TOPICS, PUBLIC_TOPIC

# Local: hit the container directly, no auth. Cloud: point MCP_URL at the APIM gateway and
# set INGEST_TOKEN to a bearer with the Ingest.Write app role — APIM enforces it. Vectors
# are computed by THIS process's embedding provider, so run it with the same provider/width
# the deployment queries with (jina, dim 1024) or retrieval is noise.
MCP = os.getenv("MCP_URL", "http://localhost:8090")
TOKEN = os.getenv("INGEST_TOKEN", "")
HEADERS = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}

docs = [
    {"content": text, "isPublic": True, "department": PUBLIC_TOPIC["department"],
     "sensitivityLabel": "public"}
    for text in PUBLIC_TOPIC["docs"]
]
for group, topic in GROUP_TOPICS.items():
    for text in topic["docs"]:
        docs.append({"content": text, "securityGroups": [group], "department": group})

print(f"seeding {len(docs)} chunks: {len(PUBLIC_TOPIC['docs'])} public + "
      + ", ".join(f"{len(t['docs'])} {g}" for g, t in GROUP_TOPICS.items()))

vectors = embed([d["content"] for d in docs], TASK_PASSAGE)
items = [{**d, "vector": v} for d, v in zip(docs, vectors)]

r = requests.post(f"{MCP}/ingest", json={"items": items}, headers=HEADERS, timeout=60)
r.raise_for_status()
print("seed:", r.status_code, r.json())
