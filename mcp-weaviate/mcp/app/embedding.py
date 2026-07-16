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


def provider() -> str:
    return os.getenv("EMBEDDING_PROVIDER", "jina").lower()


def validate_config() -> None:
    """Raise unless this process can actually embed. Called at startup.

    Without this a missing key surfaces as a 500 on the first search instead of a
    failed boot, so a misconfigured revision goes live looking healthy.
    """
    p = provider()
    if p not in _PROVIDERS:
        raise ValueError(
            f"Unknown EMBEDDING_PROVIDER: {p!r} (want {' or '.join(map(repr, _PROVIDERS))})"
        )
    if p == "jina" and not os.getenv("JINA_API_KEY"):
        raise ValueError("EMBEDDING_PROVIDER=jina requires JINA_API_KEY")
    dim()  # ValueError here beats a confusing failure deep in a query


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
    vectors = [item["embedding"] for item in sorted(data, key=lambda d: d["index"])]
    # A model that ignores `dimensions` returns its native width, which Weaviate then
    # rejects per-query with an opaque "vector lengths don't match". Say so here instead.
    if vectors and len(vectors[0]) != dim():
        raise ValueError(
            f"{body['model']} returned {len(vectors[0])}-dim vectors but EMBEDDING_DIM={dim()}"
        )
    return vectors


# One registry so embed() and validate_config() can't disagree about what's supported.
_PROVIDERS = {"jina": _jina, "fake": _fake}


def embed(texts: list[str], task: str) -> list[list[float]]:
    if not texts:
        return []
    validate_config()
    return _PROVIDERS[provider()](texts, task)


def embed_one(text: str, task: str) -> list[float]:
    return embed([text], task)[0]
