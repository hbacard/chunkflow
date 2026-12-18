"""Shared data model and record builders for the chunk pipeline."""

import hashlib
import os
import uuid
from dataclasses import dataclass


def _stable_id(*parts: str) -> str:
    # deterministic id so re-ingesting the same doc upserts instead of duplicating
    # valid Qdrant point id: Qdrant rejects raw hex, it needs an int or a UUID
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()
    return str(uuid.UUID(hex=digest[:32]))


@dataclass
class Section:
    """A contiguous block of document text under one heading path.

    Parameters
    ----------
    text : str
        Body text of the section.
    heading_path : str
        " > "-joined heading path from the document root.
    page_number : int | None
        Source page number (PDF only), else None.
    source_file : str
        File name the section was parsed from.
    """

    text: str
    heading_path: str
    page_number: int | None
    source_file: str
    is_code: bool = False
    group_sections: bool = False


def parent_record(
    section: Section, text: str, source_url: str | None, token_count: int
) -> dict:
    """Build a parent chunk record from a section.

    Parameters
    ----------
    section : Section
        Section providing the parent's metadata (file, heading path, page).
    text : str
        Full merged text of the parent's sections.
    source_url : str | None
        Optional URL of the source file.
    token_count : int
        Number of tokens in the parent text.

    Returns
    -------
    dict
        Parent chunk record with a fresh id and ``chunk_type="parent"``.
    """
    return {
        "id": _stable_id(
            "parent",
            section.source_file,
            section.heading_path,
            str(section.page_number),
            text,
        ),
        "text": text,
        "chunk_type": "parent",
        "source_file": section.source_file,
        "source_url": source_url,
        "page_number": section.page_number,
        "heading_path": section.heading_path,
        "parent_id": None,
        "token_count": token_count,
    }


def child_record(
    parent: dict,
    text: str,
    child_index: int,
    token_count: int,
    heading_path: str | None = None,
    page_number: int | None = None,
) -> dict:
    """Build a child chunk record linked to its parent record.

    Parameters
    ----------
    parent : dict
        Parent record the child belongs to.
    text : str
        Child chunk text.
    child_index : int
        Zero-based index of the child within its parent.
    token_count : int
        Number of tokens in the child text.
    heading_path : str | None
        Heading path of the section the child comes from (defaults to the
        parent's, which is the path of the parent's *first* section).
    page_number : int | None
        Page of the section the child comes from (defaults to the parent's).

    Returns
    -------
    dict
        Child chunk record inheriting the parent's metadata with ``chunk_type="child"``.
    """
    return {
        "id": _stable_id("child", parent["id"], str(child_index), text),
        "text": text,
        "chunk_type": "child",
        "source_file": parent["source_file"],
        "source_url": parent["source_url"],
        "page_number": parent["page_number"] if page_number is None else page_number,
        "heading_path": parent["heading_path"]
        if heading_path is None
        else heading_path,
        "parent_id": parent["id"],
        "child_index": child_index,
        "token_count": token_count,
    }


def contextual_text(record: dict) -> str:
    """Text actually embedded (dense) and indexed (BM25) for a child record.

    A child chunk alone often lacks the words that identify it ("Run the command
    below" says nothing about *what* is installed). Prefixing it with its document
    and section path ("guide.md > Installation > Linux") puts that context into
    both vectors, which markedly improves recall on short or pronoun-heavy chunks.
    The stored ``text`` payload is left untouched. Disable with
    ``CHUNKFLOW_CONTEXTUAL=0``.

    Parameters
    ----------
    record : dict
        A chunk record with ``text`` and optional ``source_file``/``heading_path``.

    Returns
    -------
    str
        ``"<source> > <heading path>\\n\\n<text>"`` (or the bare text if disabled).
    """
    text = record["text"]
    if os.environ.get("CHUNKFLOW_CONTEXTUAL", "1").lower() in ("0", "false", "no"):
        return text
    header = " > ".join(
        p for p in (record.get("source_file"), record.get("heading_path")) if p
    )
    return f"{header}\n\n{text}" if header else text
