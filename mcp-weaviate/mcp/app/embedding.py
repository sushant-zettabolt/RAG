import hashlib
import os

import requests

# Jina is task-aware: a query and the passage it should match use different LoRA
# adapters, so embedding both with the same task degrades retrieval.
TASK_QUERY = "retrieval.query"
TASK_PASSAGE = "retrieval.passage"

JINA_URL = "https://api.jina.ai/v1/embeddings"


def dim() -> int:
    return int(os.getenv("EMBEDDING_DIM", "1024"))


def _fake(texts: list[str], task: str) -> list[list[float]]:
    # Deterministic, offline, dimension-correct. Keeps the local stack and the test
    # suite runnable with no Jina key and no network. Similar text is NOT nearby in
    # this space — it is a stand-in for plumbing, never a semantic embedder.
    n = dim()
    out = []
    for t in texts:
        digest = hashlib.sha256(f"{task}:{t}".encode()).digest()
        raw = (digest * (n // len(digest) + 1))[:n]
        out.append([b / 255.0 for b in raw])
    return out


def _jina(texts: list[str], task: str) -> list[list[float]]:
    body = {
        "model": os.getenv("EMBEDDING_MODEL", "jina-embeddings-v3"),
        "input": texts,
        "task": task,
        "dimensions": dim(),
    }
    r = requests.post(
        JINA_URL,
        json=body,
        headers={"Authorization": f"Bearer {os.environ['JINA_API_KEY']}"},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()["data"]
    return [item["embedding"] for item in sorted(data, key=lambda d: d["index"])]


def embed(texts: list[str], task: str) -> list[list[float]]:
    if not texts:
        return []
    provider = os.getenv("EMBEDDING_PROVIDER", "jina").lower()
    if provider == "fake":
        return _fake(texts, task)
    if provider == "jina":
        return _jina(texts, task)
    raise ValueError(f"Unknown EMBEDDING_PROVIDER: {provider!r} (want 'jina' or 'fake')")


def embed_one(text: str, task: str) -> list[float]:
    return embed([text], task)[0]
