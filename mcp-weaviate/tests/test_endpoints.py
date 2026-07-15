import os

import pytest
import requests

TIMEOUT = 10
# Must match EMBEDDING_DIM — Weaviate rejects a query vector whose length differs
# from the collection's. These assertions turn on the where-filter, not similarity,
# so the values themselves are arbitrary.
DIM = int(os.getenv("EMBEDDING_DIM", "1024"))
VEC_PUBLIC = [0.10] * DIM
VEC_FINANCE = [0.20] * DIM
VEC_LEGAL = [0.30] * DIM


def test_health(base_url):
    r = requests.get(f"{base_url}/health", timeout=TIMEOUT)
    assert r.status_code == 200
    assert r.json()["weaviate_ready"] is True


def test_public_returns_only_public_chunks(base_url):
    r = requests.post(f"{base_url}/public", json={"vector": VEC_PUBLIC, "k": 5}, timeout=TIMEOUT)
    assert r.status_code == 200
    chunks = r.json()["chunks"]
    assert len(chunks) >= 1
    assert all(c.get("department") not in ("Finance", "Legal") for c in chunks)


def test_public_ignores_spoofed_auth_header(base_url, auth):
    # Even with a real-looking group header, /public must never return non-public chunks.
    r = requests.post(
        f"{base_url}/public",
        json={"vector": VEC_FINANCE, "k": 5},
        headers=auth("finance"),
        timeout=TIMEOUT,
    )
    assert r.status_code == 200
    assert all(c.get("department") != "Finance" for c in r.json()["chunks"])


def test_retrieve_finance_sees_finance_doc(base_url, auth):
    r = requests.post(
        f"{base_url}/retrieve",
        json={"vector": VEC_FINANCE, "k": 5},
        headers=auth("finance"),
        timeout=TIMEOUT,
    )
    assert r.status_code == 200
    chunks = r.json()["chunks"]
    assert any(c.get("department") == "Finance" for c in chunks)


def test_retrieve_finance_does_not_leak_legal(base_url, auth):
    # Query right at Legal's vector while authorized only for Finance —
    # the where-filter must exclude Legal regardless of similarity.
    r = requests.post(
        f"{base_url}/retrieve",
        json={"vector": VEC_LEGAL, "k": 5},
        headers=auth("finance"),
        timeout=TIMEOUT,
    )
    assert r.status_code == 200
    assert all(c.get("department") != "Legal" for c in r.json()["chunks"])


def test_retrieve_no_groups_fails_closed(base_url, auth):
    r = requests.post(
        f"{base_url}/retrieve",
        json={"vector": VEC_FINANCE, "k": 5},
        headers=auth("none"),
        timeout=TIMEOUT,
    )
    assert r.status_code == 200
    assert r.json()["chunks"] == []


def test_ingest_rejects_wrong_vector_length(base_url, env, auth):
    # Weaviate fails these objects individually rather than raising, so /ingest must
    # inspect the batch — it used to report {"ingested": N} while writing nothing.
    if env["_active"] != "local":
        pytest.skip("writes a deliberately-invalid object; local only")
    payload = {"items": [{"content": "wrong dimensionality probe", "vector": [0.5] * (DIM // 2)}]}
    r = requests.post(f"{base_url}/ingest", json=payload, headers=auth("ingest"), timeout=TIMEOUT)
    assert r.status_code != 200, f"silently accepted a bad vector: {r.text}"


def test_ingest_then_retrieve_roundtrip(base_url, env, auth):
    if env["_active"] != "local":
        pytest.skip("roundtrip uses a synthetic security group only meaningful in local header-auth mode")
    probe_vector = [0.77] * DIM
    payload = {
        "items": [{
            "content": "pytest roundtrip probe document",
            "vector": probe_vector,
            "securityGroups": ["QA-Test"],
            "department": "QA",
        }]
    }
    r = requests.post(f"{base_url}/ingest", json=payload, headers=auth("ingest"), timeout=TIMEOUT)
    assert r.status_code == 200
    assert r.json()["ingested"] == 1

    r = requests.post(
        f"{base_url}/retrieve",
        json={"vector": probe_vector, "k": 3},
        headers={"X-Auth-Groups": "QA-Test"},
        timeout=TIMEOUT,
    )
    assert r.status_code == 200
    assert any(c.get("content") == "pytest roundtrip probe document" for c in r.json()["chunks"])
