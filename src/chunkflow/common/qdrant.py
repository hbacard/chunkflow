"""Qdrant client factory.

``QDRANT_URL`` / ``--url`` accepts:

* ``http(s)://host:port`` — a Qdrant server (Docker, cloud);
* ``:memory:`` — an in-process, throw-away collection (tests, demos);
* any other value — a local directory used by Qdrant's embedded mode, so small
  corpora can be indexed and searched without running Docker at all.
"""

from qdrant_client import AsyncQdrantClient


def make_qdrant(url: str) -> AsyncQdrantClient:
    """Return an async Qdrant client for a server URL, ``:memory:`` or a path."""
    if url.startswith(("http://", "https://")):
        return AsyncQdrantClient(url=url)
    if url == ":memory:":
        return AsyncQdrantClient(location=":memory:")
    return AsyncQdrantClient(path=url)
