"""Stage 3: upsert chunk records into a Qdrant collection with hybrid (dense + BM25 sparse) vectors."""

import json
import logging
import os
from pathlib import Path

from fastembed import SparseTextEmbedding
from qdrant_client import AsyncQdrantClient, models

from chunkflow.common.lang import bm25_language
from chunkflow.common.qdrant import make_qdrant
from chunkflow.common.records import contextual_text

DEFAULT_COLLECTION = "chunkflow"
DEFAULT_DIM = 768
SPARSE_MODEL = "Qdrant/bm25"
MAX_UPSERT_BYTES = (
    8 * 1024 * 1024
)  # Qdrant caps request payloads at 32 MiB; stay well below

_embedder: SparseTextEmbedding | None = None
log = logging.getLogger(__name__)


def _sparse_embedder() -> SparseTextEmbedding:
    """Return a lazily-initialized BM25 sparse embedder (cached).

    Returns
    -------
    SparseTextEmbedding
        The fastembed sparse embedder for ``Qdrant/bm25`` (stemming and stop
        words in the language given by ``CHUNKFLOW_LANG``/``CHUNKFLOW_BM25_LANG``).
    """
    global _embedder
    if _embedder is None:
        _embedder = SparseTextEmbedding(SPARSE_MODEL, language=bm25_language())
    return _embedder


def infer_dim(records: list[dict]) -> int:
    """Dense dimension of the first embedded record, else ``EMBEDDING_DIM``."""
    for r in records:
        if r.get("dense_vector"):
            return len(r["dense_vector"])
    return _dim()


def _dim() -> int:
    """Read the embedding dimension from ``EMBEDDING_DIM`` (default 768).

    Returns
    -------
    int
        Embedding vector dimension.
    """
    return int(os.environ.get("EMBEDDING_DIM", str(DEFAULT_DIM)))


INDEXED_FIELDS = ("chunk_type", "parent_id", "source_file", "source")


async def _ensure_collection(
    client: AsyncQdrantClient, collection: str, dim: int
) -> None:
    """Create the collection if it does not exist yet, then make sure it is tuned.

    Creates a ``dense`` (COSINE, ``dim``) vector space and a ``sparse`` vector
    space with the IDF modifier (required for real BM25 scoring with the
    ``Qdrant/bm25`` model: without it, sparse scores are plain term frequencies).
    Keyword payload indexes are created on the fields used by filters and by
    parent grouping so filtered hybrid search stays fast on large collections.

    Parameters
    ----------
    client : AsyncQdrantClient
        Qdrant client.
    collection : str
        Collection name.
    dim : int
        Dense vector dimension.
    """
    if not await client.collection_exists(collection):
        try:
            await client.create_collection(
                collection,
                vectors_config={
                    "dense": models.VectorParams(
                        size=dim, distance=models.Distance.COSINE
                    )
                },
                sparse_vectors_config={
                    "sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)
                },
            )
        except Exception:
            # another concurrent caller created it in between; fine if it now exists
            if not await client.collection_exists(collection):
                raise
    else:
        await _upgrade_sparse_idf(client, collection)
    await _ensure_indexes(client, collection)


async def _upgrade_sparse_idf(client: AsyncQdrantClient, collection: str) -> None:
    """Enable the IDF modifier on collections created by older versions."""
    try:
        info = await client.get_collection(collection)
        sparse = (info.config.params.sparse_vectors or {}).get("sparse")
        if sparse is not None and sparse.modifier != models.Modifier.IDF:
            await client.update_collection(
                collection,
                sparse_vectors_config={
                    "sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)
                },
            )
            log.info("enabled IDF modifier on '%s' sparse vectors", collection)
    except Exception as exc:  # noqa: BLE001 - best effort, never block ingestion
        log.warning("could not enable IDF on '%s': %s", collection, exc)


async def _ensure_indexes(client: AsyncQdrantClient, collection: str) -> None:
    """Create keyword payload indexes used by filters and grouping (idempotent)."""
    if "Local" in type(getattr(client, "_client", None)).__name__:
        return  # embedded/local mode ignores payload indexes
    for field in INDEXED_FIELDS:
        try:
            await client.create_payload_index(
                collection, field, models.PayloadSchemaType.KEYWORD
            )
        except Exception as exc:  # noqa: BLE001 - already exists / race
            log.debug("payload index %s: %s", field, exc)


def _points(records: list[dict], dim: int) -> list[models.PointStruct]:
    """Convert records into Qdrant points with hybrid vectors and payloads.

    Child records get their dense vector plus a client-side BM25 sparse vector;
    parent records carry no vector at all (they are only fetched by id), which
    keeps them out of the HNSW graph and saves ``dim`` floats per parent.

    Parameters
    ----------
    records : list[dict]
        Chunk records.
    dim : int
        Dense vector dimension (unused since parents carry no vector).

    Returns
    -------
    list[models.PointStruct]
        Qdrant points ready for upsert.
    """
    children = [r for r in records if r["chunk_type"] == "child"]
    sparse_by_id = {}
    if children:
        embeddings = _sparse_embedder().embed([contextual_text(r) for r in children])
        sparse_by_id = {
            r["id"]: models.SparseVector(
                indices=e.indices.tolist(), values=e.values.tolist()
            )
            for r, e in zip(children, embeddings)
        }
    points = []
    for r in records:
        if r["chunk_type"] == "child":
            vector = {"dense": r["dense_vector"], "sparse": sparse_by_id[r["id"]]}
        else:
            vector = {}
        payload = {k: v for k, v in r.items() if k not in ("id", "dense_vector")}
        points.append(models.PointStruct(id=r["id"], vector=vector, payload=payload))
    return points


async def ingest(
    records: list[dict],
    client: AsyncQdrantClient,
    collection: str,
    dim: int,
    replace: bool = False,
) -> None:
    """Ensure the collection exists and upsert all records as points.

    Points are upserted in batches so a request stays under Qdrant's
    32 MiB payload limit even for large corpora.

    Parameters
    ----------
    records : list[dict]
        Chunk records to upsert.
    client : AsyncQdrantClient
        Qdrant client.
    collection : str
        Collection name.
    dim : int
        Dense vector dimension.
    replace : bool
        After upserting, delete the points of the same ``source_file`` values that
        are not part of ``records``. Point ids depend on the text, so without this
        an edited document leaves its old chunks behind and they keep matching.
    """
    await _ensure_collection(client, collection, dim)
    points = _points(records, dim)
    batch: list[models.PointStruct] = []
    batch_bytes = 0
    for p in points:
        p_bytes = len(json.dumps(p.model_dump(), default=str))
        if batch and batch_bytes + p_bytes > MAX_UPSERT_BYTES:
            await client.upsert(collection, points=batch)
            batch, batch_bytes = [], 0
        batch.append(p)
        batch_bytes += p_bytes
    if batch:
        await client.upsert(collection, points=batch)
    if replace:
        await delete_stale(client, collection, records)


async def delete_stale(
    client: AsyncQdrantClient, collection: str, records: list[dict]
) -> None:
    """Delete points of the records' source files that are not in ``records``."""
    ids_by_source: dict[str, list[str]] = {}
    for r in records:
        if r.get("source_file"):
            ids_by_source.setdefault(r["source_file"], []).append(r["id"])
    for source, ids in ids_by_source.items():
        await client.delete(
            collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="source_file", match=models.MatchValue(value=source)
                        )
                    ],
                    must_not=[models.HasIdCondition(has_id=ids)],
                )
            ),
        )


async def delete_sources(
    client: AsyncQdrantClient, collection: str, sources: list[str]
) -> None:
    """Delete every point (parents and children) of the given source files."""
    await client.delete(
        collection,
        points_selector=models.FilterSelector(
            filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="source_file", match=models.MatchAny(any=sources)
                    )
                ]
            )
        ),
    )


async def run(
    input_path: str,
    collection: str = DEFAULT_COLLECTION,
    url: str = "http://localhost:6333",
    replace: bool = True,
) -> None:
    """Load records from JSON and upsert them into Qdrant.

    Parameters
    ----------
    input_path : str
        Path of the input embedded_chunks.json file.
    collection : str
        Qdrant collection name (default ``chunkflow``).
    url : str
        Qdrant REST URL (default ``http://localhost:6333``).
    replace : bool
        Remove stale chunks of re-ingested source files (see :func:`ingest`).
    """
    records = json.loads(Path(input_path).read_text(encoding="utf-8"))
    client = make_qdrant(url)
    try:
        await ingest(records, client, collection, infer_dim(records), replace=replace)
    finally:
        await client.close()
