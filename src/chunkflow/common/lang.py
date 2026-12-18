"""Document language settings.

One knob, ``CHUNKFLOW_LANG`` (ISO 639-1 code, default ``en``), drives the three
language-dependent steps: sentence splitting (pysbd), BM25 stemming/stop words
(fastembed) and OCR (Tesseract). Each can be overridden individually with
``CHUNKFLOW_BM25_LANG`` (e.g. ``french``) and ``CHUNKFLOW_OCR_LANG``
(e.g. ``fra+eng`` for mixed documents).

Changing the BM25 language changes the sparse vectors: re-index the collection
(and keep the MCP server on the same setting) after changing it.
"""

import os

# iso code -> (fastembed/snowball language, tesseract code)
LANGUAGES = {
    "en": ("english", "eng"),
    "fr": ("french", "fra+eng"),
    "de": ("german", "deu+eng"),
    "es": ("spanish", "spa+eng"),
    "it": ("italian", "ita+eng"),
    "nl": ("dutch", "nld+eng"),
    "pt": ("portuguese", "por+eng"),
    "ru": ("russian", "rus+eng"),
    "da": ("danish", "dan+eng"),
    "fi": ("finnish", "fin+eng"),
    "sv": ("swedish", "swe+eng"),
    "no": ("norwegian", "nor+eng"),
}


def lang() -> str:
    """ISO code of the documents' language (``CHUNKFLOW_LANG``, default en)."""
    return os.environ.get("CHUNKFLOW_LANG", "en").lower()


def bm25_language() -> str:
    """Snowball language name used for BM25 stemming and stop words."""
    return os.environ.get(
        "CHUNKFLOW_BM25_LANG", LANGUAGES.get(lang(), LANGUAGES["en"])[0]
    )


def ocr_language() -> str:
    """Tesseract language string used to OCR scanned PDF pages."""
    return os.environ.get(
        "CHUNKFLOW_OCR_LANG", LANGUAGES.get(lang(), LANGUAGES["en"])[1]
    )
