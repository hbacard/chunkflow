"""Serveur MCP pour ChunkFlow : outils `qdrant_store` et `qdrant_find` (hybride dense + BM25)."""

import asyncio
import os

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from qdrant_client import AsyncQdrantClient

from chunkflow.chunker.chunk import chunk_sections
from chunkflow.common.records import Section
from chunkflow.embedder.embed import embed_query, embed_records, make_client
from chunkflow.ingester.ingest import _dim, _ensure_collection, ingest
from chunkflow.ingester.retrieve import hybrid_query

load_dotenv()
QDRANT_URL = os.environ.get("QDRANT_URL", "http://localhost:6333")
COLLECTION = os.environ.get("COLLECTION_NAME", "docs_rag")

qdrant = AsyncQdrantClient(url=QDRANT_URL)
embedder = make_client()

mcp = MCPServer("remote_qdrant")


@mcp.tool()
async def qdrant_store(
    text: str,
    source: str = "",
    page: int | None = None,
    metadata: dict | None = None,
    heading: str = "",
) -> str:
    """Stocke un texte dans Qdrant (parents/enfants, recherche hybride).

    Le texte suit le même découpage que le pipeline CLI (parents bornés en
    tokens, enfants alignés sur les phrases) et le même schéma de payload
    (``source_file``, ``page_number``, ``heading_path``), donc il est filtrable
    et récupérable exactement comme un document ingéré par la CLI.

    Args:
        text: contenu à mémoriser.
        source: origine du texte (nom de fichier, URL...), filtrable côté recherche.
        page: numéro de page éventuel.
        metadata: métadonnées supplémentaires (dict JSON).
        heading: titre/section éventuel du texte.
    """
    dim = _dim()
    await _ensure_collection(qdrant, COLLECTION, dim)
    records = chunk_sections([Section(text, heading, page, source)])
    if not records:
        return "Rien à stocker (texte vide)."
    extra = metadata or {}
    for r in records:
        for k, v in extra.items():
            r.setdefault(k, v)
    await asyncio.to_thread(embed_records, records, embedder)
    await ingest(records, qdrant, COLLECTION, dim)
    n_parents = sum(r["chunk_type"] == "parent" for r in records)
    return (
        f"Stocké {n_parents} parent(s) / {len(records) - n_parents} enfant(s) "
        f"dans '{COLLECTION}'."
    )


@mcp.tool()
async def qdrant_find(
    query: str, source: str | None = None, limit: int = 5
) -> list[dict]:
    """Recherche hybride (dense + BM25) dans Qdrant, retourne les parents correspondants.

    Chaque résultat contient le texte complet du parent (``text``), sa position
    (``source_file``, ``heading_path``, ``page_number``, ``source_url``), le score
    de fusion (``score``) et l'extrait qui a matché (``matched_text``).

    Args:
        query: question ou description en langage naturel.
        source: si fourni, ne garde que les résultats de cette source.
        limit: nombre maximum de résultats.
    """
    if not await qdrant.collection_exists(COLLECTION):
        return []

    query_vector = await asyncio.to_thread(embed_query, embedder, query)
    results = await hybrid_query(
        qdrant, COLLECTION, query, query_vector, top_k=limit, source=source
    )
    return results[:limit]


if __name__ == "__main__":
    transport = "streamable-http"
    # default 0.0.0.0 keeps the documented LAN setup; bind MCP_HOST=127.0.0.1 to restrict.
    # shortcut: no auth on this server - LAN clients can read all docs and insert text;
    # add a token header check before exposing beyond a trusted network.
    port = int(os.environ.get("MCP_PORT", "8001"))
    host = os.environ.get("MCP_HOST", "0.0.0.0")
    mcp.run(transport=transport, port=port, host=host)
