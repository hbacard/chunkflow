"""Retrieval tests against Qdrant's embedded (in-memory) mode: no server needed."""

import asyncio
import re
from types import SimpleNamespace

import numpy as np
import pytest
from qdrant_client import AsyncQdrantClient, models

from chunkflow.ingester import ingest as ingest_mod
from chunkflow.ingester import retrieve as retrieve_mod
from chunkflow.ingester.ingest import _ensure_collection, ingest
from chunkflow.ingester.retrieve import hybrid_query

DIM = 4


class _FakeBM25:
    """Deterministic bag-of-words sparse embedder (stands in for fastembed)."""

    @staticmethod
    def _vec(text):
        words = sorted({w for w in re.findall(r"\w+", text.lower())})
        idx = np.array([sum(map(ord, w)) * 31 % 100003 for w in words])
        idx = np.unique(idx)
        return SimpleNamespace(indices=idx, values=np.ones(len(idx)))

    def embed(self, texts):
        return [self._vec(t) for t in texts]

    query_embed = embed


@pytest.fixture(autouse=True)
def fake_sparse(monkeypatch):
    fake = _FakeBM25()
    monkeypatch.setattr(ingest_mod, "_sparse_embedder", lambda: fake)
    monkeypatch.setattr(retrieve_mod, "_sparse_embedder", lambda: fake)


def _rec(rid, kind, text, source, parent=None, vec=None, idx=0):
    r = {
        "id": rid,
        "text": text,
        "chunk_type": kind,
        "source_file": source,
        "source_url": None,
        "page_number": None,
        "heading_path": source.upper(),
        "parent_id": parent,
        "token_count": 5,
    }
    if kind == "child":
        r["child_index"] = idx
        r["dense_vector"] = vec
    return r


P1 = "11111111-1111-1111-1111-111111111111"
P2 = "22222222-2222-2222-2222-222222222222"


def _records():
    return [
        _rec(P1, "parent", "install guide full text", "install.md"),
        _rec(
            "11111111-1111-1111-1111-000000000001",
            "child",
            "run pip install to setup",
            "install.md",
            P1,
            [1, 0, 0, 0],
            0,
        ),
        _rec(
            "11111111-1111-1111-1111-000000000002",
            "child",
            "pip install extra setup options",
            "install.md",
            P1,
            [0.9, 0.1, 0, 0],
            1,
        ),
        _rec(P2, "parent", "faq full text", "faq.md"),
        _rec(
            "22222222-2222-2222-2222-000000000001",
            "child",
            "frequently asked setup questions",
            "faq.md",
            P2,
            [0.5, 0.5, 0, 0],
            0,
        ),
    ]


def _run(coro_factory):
    async def wrapper():
        client = AsyncQdrantClient(":memory:")
        try:
            return await coro_factory(client)
        finally:
            await client.close()

    return asyncio.run(wrapper())


def test_collection_has_idf_and_parents_have_no_vector():
    async def scenario(client):
        await ingest(_records(), client, "c", DIM)
        info = await client.get_collection("c")
        assert info.config.params.sparse_vectors["sparse"].modifier == (
            models.Modifier.IDF
        )
        (parent,) = await client.retrieve("c", ids=[P1], with_vectors=True)
        assert not parent.vector

    _run(scenario)


def test_returns_distinct_parents_up_to_top_k():
    async def scenario(client):
        await ingest(_records(), client, "c", DIM)
        res = await hybrid_query(client, "c", "pip install setup", [1, 0, 0, 0], 2)
        assert [r["source_file"] for r in res] == ["install.md", "faq.md"]
        assert res[0]["chunk_type"] == "parent"
        assert res[0]["score"] >= res[1]["score"]
        assert "pip install" in res[0]["matched_text"]

    _run(scenario)


def test_source_filter_uses_source_file():
    async def scenario(client):
        await ingest(_records(), client, "c", DIM)
        res = await hybrid_query(client, "c", "setup", [1, 0, 0, 0], 5, source="faq.md")
        assert [r["source_file"] for r in res] == ["faq.md"]

    _run(scenario)


def test_ensure_collection_is_idempotent():
    async def scenario(client):
        await _ensure_collection(client, "c", DIM)
        await _ensure_collection(client, "c", DIM)
        assert await client.collection_exists("c")

    _run(scenario)
