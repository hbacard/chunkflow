"""Hybrid retrieval: RRF-fuse dense + BM25 sparse searches, then return parent records."""

import asyncio

from qdrant_client import AsyncQdrantClient, models

from chunkflow.ingester.ingest import _sparse_embedder


def _source_filter(source: str) -> models.Filter:
    """Match a source on ``source_file`` (CLI pipeline) or ``source`` (legacy MCP)."""
    return models.Filter(
        should=[
            models.FieldCondition(key=key, match=models.MatchValue(value=source))
            for key in ("source_file", "source")
        ]
    )


async def hybrid_query(
    client: AsyncQdrantClient,
    collection: str,
    query_text: str,
    query_vector: list[float],
    top_k: int = 10,
    prefetch_k: int | None = None,
    source: str | None = None,
) -> list[dict]:
    """Search child chunks with hybrid (dense + BM25) retrieval and map to parents.

    Logic flow: RRF-fuse dense and sparse prefetches over child chunks, grouped
    server-side by ``parent_id`` so exactly ``top_k`` *distinct* parents come back
    (several children of the same parent no longer eat the result budget) ->
    retrieve the parent records -> return them best first, each annotated with
    the fused ``score`` and the best-matching child text (``matched_text``).

    Parameters
    ----------
    client : AsyncQdrantClient
        Qdrant client.
    collection : str
        Collection name.
    query_text : str
        Raw query text used for the BM25 sparse search.
    query_vector : list[float]
        Dense query vector.
    top_k : int
        Number of distinct parent results to return (default 10).
    prefetch_k : int | None
        Per-vector-space candidate count before fusion; defaults to
        ``max(50, 5 * top_k)`` so grouping has enough candidates.
    source : str | None
        If given, only match children from this source file (server-side filter
        on ``source_file``, or ``source`` for points stored by older versions).

    Returns
    -------
    list[dict]
        Payloads of the matched parent records, best first, with extra keys
        ``score`` and ``matched_text``.
    """
    prefetch_k = prefetch_k or max(50, 5 * top_k)
    sparse = next(
        iter(
            await asyncio.to_thread(
                lambda: _sparse_embedder().query_embed([query_text])
            )
        )
    )
    sparse_vector = models.SparseVector(
        indices=sparse.indices.tolist(), values=sparse.values.tolist()
    )
    must: list = [
        models.FieldCondition(key="chunk_type", match=models.MatchValue(value="child"))
    ]
    if source:
        # filter server-side, not after limiting to top_k (avoids dropping valid hits)
        must.append(_source_filter(source))
    query_filter = models.Filter(must=must)
    result = await client.query_points_groups(
        collection_name=collection,
        group_by="parent_id",
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        prefetch=[
            models.Prefetch(
                query=query_vector, using="dense", limit=prefetch_k, filter=query_filter
            ),
            models.Prefetch(
                query=sparse_vector,
                using="sparse",
                limit=prefetch_k,
                filter=query_filter,
            ),
        ],
        query_filter=query_filter,
        limit=top_k,
        group_size=1,
        with_payload=True,
    )
    best: dict[str, tuple[float, str]] = {}
    order: list[str] = []
    for group in result.groups:
        if not group.hits:
            continue
        hit = group.hits[0]
        pid = str(group.id)
        best[pid] = (hit.score, (hit.payload or {}).get("text", ""))
        order.append(pid)
    if not order:
        return []
    parents = {str(p.id): p for p in await client.retrieve(collection, ids=order)}
    out = []
    for pid in order:
        parent = parents.get(pid)
        if parent is None:
            continue
        score, matched = best[pid]
        out.append({**parent.payload, "score": score, "matched_text": matched})
    return out
