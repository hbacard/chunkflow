"""Stage 2: embed child chunk texts via an OpenAI-compatible /v1/embeddings endpoint.

Retrieval-tuned embedding models expect different *prompts* for queries and for
documents (asymmetric search). Using them is one of the cheapest retrieval wins
there is, so known model families get the right prefixes automatically; any model
can be configured with ``EMBEDDING_QUERY_PREFIX`` / ``EMBEDDING_DOC_PREFIX``
(``{title}`` in the document prefix is replaced by the chunk's section title).
"""

import json
import logging
import os
import time
from pathlib import Path

import httpx

from chunkflow.common.records import contextual_text

BATCH_SIZE = 32
DEFAULT_BASE_URL = "http://localhost:11434"
DEFAULT_MODEL = "embeddinggemma-2:440m"
MAX_RETRIES = 4
_RETRY_STATUS = {408, 429, 500, 502, 503, 504}

log = logging.getLogger(__name__)

_SEARCH_INSTRUCT = "Represent this sentence for searching relevant passages: "
# (substring of the model name, query prefix, document prefix)
KNOWN_PROMPTS: list[tuple[str, str, str]] = [
    ("embeddinggemma", "task: search result | query: ", "title: {title} | text: "),
    ("nomic-embed", "search_query: ", "search_document: "),
    ("e5-", "query: ", "passage: "),
    ("bge-m3", "", ""),
    ("bge", _SEARCH_INSTRUCT, ""),
    ("mxbai-embed", _SEARCH_INSTRUCT, ""),
    ("arctic-embed", _SEARCH_INSTRUCT, ""),
    (
        "qwen3-embedding",
        (
            "Instruct: Given a web search query, retrieve relevant passages that "
            "answer the query\nQuery: "
        ),
        "",
    ),
]


def model_name() -> str:
    """Return the configured embedding model name."""
    return os.environ.get("EMBEDDING_MODEL", DEFAULT_MODEL)


def prompts(model: str | None = None) -> tuple[str, str]:
    """Return ``(query_prefix, doc_prefix)`` for ``model``.

    Environment variables ``EMBEDDING_QUERY_PREFIX`` / ``EMBEDDING_DOC_PREFIX``
    win when set (even to an empty string); otherwise known families are matched
    by substring of the model name, and unknown models get no prefix.
    """
    name = (model or model_name()).lower()
    query, doc = "", ""
    for key, q, d in KNOWN_PROMPTS:
        if key in name:
            query, doc = q, d
            break
    query = os.environ.get("EMBEDDING_QUERY_PREFIX", query)
    doc = os.environ.get("EMBEDDING_DOC_PREFIX", doc)
    return query, doc


def document_input(record: dict) -> str:
    """Build the string sent to the embedding model for a child record."""
    _, doc = prompts()
    heading = record.get("heading_path") or ""
    title = heading.rsplit(" > ", 1)[-1] if heading else "none"
    return doc.replace("{title}", title) + contextual_text(record)


def make_client() -> httpx.Client:
    """Build an HTTP client for the embedding endpoint.

    The base URL comes from the ``EMBEDDING_BASE_URL`` env var, defaulting to
    ``http://localhost:11434`` with a 60s timeout. When ``EMBEDDING_API_KEY``
    is set it is sent as a Bearer token (OpenAI-compatible auth); Ollama
    ignores it, so any value works.

    Returns
    -------
    httpx.Client
        Configured client for embedding requests.
    """
    api_key = os.environ.get("EMBEDDING_API_KEY")
    return httpx.Client(
        base_url=os.environ.get("EMBEDDING_BASE_URL", DEFAULT_BASE_URL),
        timeout=httpx.Timeout(60.0),
        headers={"Authorization": f"Bearer {api_key}"} if api_key else None,
    )


def _embed(client: httpx.Client, text: str) -> list[float]:
    """Embed a single raw text (no prompt prefix) via the embeddings endpoint."""
    return _embed_batch(client, [text])[0]


def embed_query(client: httpx.Client, query: str) -> list[float]:
    """Embed a search query with the model's query prompt."""
    q, _ = prompts()
    return _embed(client, q + query)


def _embed_batch(client: httpx.Client, texts: list[str]) -> list[list[float]]:
    """Embed one batch of texts, retrying transient failures with backoff.

    Parameters
    ----------
    client : httpx.Client
        Client for embedding requests.
    texts : list[str]
        Texts to embed.

    Returns
    -------
    list[list[float]]
        One embedding vector per input text, in the same order.
    """
    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = client.post(
                "/v1/embeddings", json={"model": model_name(), "input": texts}
            )
            if resp.status_code not in _RETRY_STATUS or attempt == MAX_RETRIES:
                resp.raise_for_status()
                data = sorted(resp.json()["data"], key=lambda d: d.get("index", 0))
                return [d["embedding"] for d in data]
            reason = f"HTTP {resp.status_code}"
        except httpx.TransportError as exc:
            if attempt == MAX_RETRIES:
                raise
            reason = repr(exc)
        delay = 2**attempt
        log.warning("embedding request failed (%s), retrying in %ss", reason, delay)
        time.sleep(delay)
    raise RuntimeError("unreachable")  # pragma: no cover


def embed_records(records: list[dict], client: httpx.Client) -> list[dict]:
    """Add a ``dense_vector`` to every child record, in batches.

    Parameters
    ----------
    records : list[dict]
        Chunk records; only ``chunk_type == "child"`` are embedded.
    client : httpx.Client
        Client for embedding requests.

    Returns
    -------
    list[dict]
        The same records list, mutated with dense vectors added.
    """
    children = [r for r in records if r["chunk_type"] == "child"]
    for i in range(0, len(children), BATCH_SIZE):
        batch = children[i : i + BATCH_SIZE]
        vectors = _embed_batch(client, [document_input(r) for r in batch])
        for rec, vec in zip(batch, vectors):
            rec["dense_vector"] = vec
        log.info(
            "embedded %d/%d chunks", min(i + BATCH_SIZE, len(children)), len(children)
        )
    return records


def run(input_path: str, output_path: str) -> None:
    """Embed all child chunks in a chunks.json file and write the result.

    Parameters
    ----------
    input_path : str
        Path of the input chunks.json file.
    output_path : str
        Path of the output embedded_chunks.json file.
    """
    records = json.loads(Path(input_path).read_text(encoding="utf-8"))
    with make_client() as client:
        embed_records(records, client)
    Path(output_path).write_text(
        json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8"
    )
