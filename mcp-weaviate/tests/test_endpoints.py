"""Covers the REST surface, which is now only /health and /ingest.

Retrieval moved entirely to MCP (tests/test_mcp.py). The tests here that assert
/retrieve and /public are *gone* are load-bearing: if either answers again, the RBAC
filter has a second home and the MCP tests no longer cover every read path.
"""
import os

import pytest
import requests

TIMEOUT = 10
# Must match EMBEDDING_DIM — /ingest rejects vectors of any other length.
DIM = int(os.getenv("EMBEDDING_DIM", "1024"))


def test_health(base_url):
    r = requests.get(f"{base_url}/health", timeout=TIMEOUT)
    assert r.status_code == 200
    assert r.json()["weaviate_ready"] is True


@pytest.mark.parametrize("path", ["/retrieve", "/public"])
def test_rest_retrieval_endpoints_are_gone(base_url, path):
    r = requests.post(f"{base_url}{path}", json={"vector": [0.1] * DIM, "k": 5}, timeout=TIMEOUT)
    assert r.status_code == 404, f"{path} still answers: {r.status_code} {r.text[:200]}"


def test_ingest_rejects_wrong_vector_length(base_url, env, auth):
    # Caught up front now, but the batch's failed_objects check stays behind it:
    # Weaviate fails objects individually rather than raising, so /ingest once
    # reported {"ingested": N} while writing nothing.
    if env["_active"] != "local":
        pytest.skip("writes a deliberately-invalid object; local only")
    payload = {"items": [{"content": "wrong dimensionality probe", "vector": [0.5] * (DIM // 2)}]}
    r = requests.post(f"{base_url}/ingest", json=payload, headers=auth("ingest"), timeout=TIMEOUT)
    assert r.status_code == 422, f"silently accepted a bad vector: {r.status_code} {r.text}"


def test_ingest_rejects_empty_batch(base_url, auth):
    r = requests.post(f"{base_url}/ingest", json={"items": []}, headers=auth("ingest"), timeout=TIMEOUT)
    assert r.status_code == 422
