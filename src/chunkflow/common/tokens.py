"""Token counting shared by the chunker and the MCP server.

``tiktoken`` (``cl100k_base``) is used when available. Its encoding file is
downloaded on first use, which fails on air-gapped machines; in that case a
deterministic regex approximation is used instead so chunking still works
offline (budgets become approximate, ~±15%).
"""

import logging
import re
from functools import lru_cache

log = logging.getLogger(__name__)

_APPROX = re.compile(r"\w{1,4}|[^\w\s]")


@lru_cache(maxsize=1)
def _encoder():
    try:
        import tiktoken

        return tiktoken.get_encoding("cl100k_base")
    except Exception as exc:  # noqa: BLE001 - network error, missing cache
        log.warning("tiktoken unavailable (%s); using approximate token counts", exc)
        return None


def encode(text: str) -> list[int]:
    """Tokenize ``text``; special-token substrings (e.g. ``<|endoftext|>``) are
    treated as plain text instead of raising."""
    enc = _encoder()
    if enc is not None:
        return enc.encode(text, disallowed_special=())
    return [hash(m) & 0xFFFF for m in _APPROX.findall(text)]


def count_tokens(text: str) -> int:
    """Return the number of tokens in ``text``."""
    return len(encode(text))
