"""Parent-child chunking: group sections into parent records, split text into child records.

Logic flow:
    1. Group consecutive sections into parent groups bounded by ``parent_tokens``.
    2. Emit one parent record per group (Markdown text, one heading line per
       section so the LLM sees the structure of what it receives).
    3. Split each *section* of the group into structure-aware child chunks bounded
       by ``child_tokens``: blocks (paragraphs, lists, tables, code, math) are packed
       whole; an oversized block is cut along its seams (sentences, list items,
       table rows with the header repeated, code lines). Consecutive children share
       a small sentence overlap. Children never span two sections, so each child
       carries its own exact ``heading_path`` / ``page_number``.
"""

from chunkflow.chunker.blocks import (
    atoms,
    block_kind,
    sentences,
    split_blocks,
    split_oversized,
)
from chunkflow.common.records import Section, child_record, parent_record
from chunkflow.common.tokens import count_tokens

PARENT_TOKENS = 2000
CHILD_TOKENS = 400
CHILD_OVERLAP = 50


def chunk_sections(
    sections: list[Section],
    url_map: dict[str, str] | None = None,
    parent_tokens: int = PARENT_TOKENS,
    child_tokens: int = CHILD_TOKENS,
    overlap_tokens: int = CHILD_OVERLAP,
) -> list[dict]:
    """Turn document sections into parent/child chunk records.

    Parameters
    ----------
    sections : list[Section]
        Sections of a single document, in reading order.
    url_map : dict[str, str] | None
        Optional mapping of source file name to source URL.
    parent_tokens : int
        Token budget of a parent (the context returned to the LLM).
    child_tokens : int
        Token budget of a child (the unit that is embedded and matched).
        Smaller children give sharper matches; parents restore the context.
    overlap_tokens : int
        Maximum number of tokens of trailing sentences repeated at the start of
        the next child of the same section (0 disables overlap).

    Returns
    -------
    list[dict]
        Parent records followed by their child records, ready to persist.
    """
    url_map = url_map or {}
    records: list[dict] = []
    for group in _parent_groups(sections, parent_tokens):
        text = _parent_text(group)
        n_tokens = count_tokens(text)
        if not n_tokens:
            continue
        first = group[0]
        parent = parent_record(first, text, url_map.get(first.source_file), n_tokens)
        records.append(parent)
        index = 0
        for section in group:
            if section.is_code:
                pieces = _code_children(section.text, child_tokens)
            else:
                pieces = split_children(section.text, child_tokens, overlap_tokens)
            for piece in pieces:
                records.append(
                    child_record(
                        parent,
                        piece,
                        index,
                        count_tokens(piece),
                        heading_path=section.heading_path,
                        page_number=section.page_number,
                    )
                )
                index += 1
    return records


def _parent_text(group: list[Section]) -> str:
    """Join a group's sections as Markdown, re-adding a heading per section."""
    if group[0].is_code:
        return "\n\n".join(s.text.strip("\n") for s in group).strip()
    parts: list[str] = []
    prev_heading = None
    for s in group:
        body = s.text.strip()
        if s.heading_path and s.heading_path != prev_heading and len(group) > 1:
            names = s.heading_path.split(" > ")
            parts.append(f"{'#' * min(len(names), 6)} {names[-1]}")
        prev_heading = s.heading_path
        if body:
            parts.append(body)
    return "\n\n".join(parts).strip()


def _parent_groups(
    sections: list[Section], parent_tokens: int = PARENT_TOKENS
) -> list[list[Section]]:
    """Group consecutive sections into token-bounded parent groups.

    A standalone section (no page number and not marked mergeable) or one that
    already exceeds ``parent_tokens`` forms its own group. Otherwise sections
    accumulate until adding the next would exceed ``parent_tokens``.

    Parameters
    ----------
    sections : list[Section]
        Sections of a single document, in reading order.
    parent_tokens : int
        Token budget of a parent group.

    Returns
    -------
    list[list[Section]]
        Groups of sections, each to become one parent record.
    """
    groups: list[list[Section]] = []
    current: list[Section] = []
    current_tokens = 0
    for section in sections:
        tokens = count_tokens(section.text)
        merges_with_neighbors = section.is_code or section.group_sections
        if (
            section.page_number is None and not merges_with_neighbors
        ) or tokens >= parent_tokens:
            if current:
                groups.append(current)
                current, current_tokens = [], 0
            groups.append([section])
        elif not current:
            current = [section]
            current_tokens = tokens
        elif current_tokens + tokens > parent_tokens:
            groups.append(current)
            current = [section]
            current_tokens = tokens
        else:
            current.append(section)
            current_tokens += tokens
    if current:
        groups.append(current)
    return groups


def _code_children(text: str, budget: int) -> list[str]:
    """A code unit stays whole when it fits, else is cut at blank lines/lines."""
    text = text.strip("\n")
    if not text.strip():
        return []
    if count_tokens(text) <= budget:
        return [text]
    return split_oversized(text, budget, kind="code")


def split_children(
    text: str, budget: int = CHILD_TOKENS, overlap: int = CHILD_OVERLAP
) -> list[str]:
    """Split Markdown text into structure-aware child chunks.

    Parameters
    ----------
    text : str
        Section text (Markdown).
    budget : int
        Maximum tokens per chunk (a single sentence longer than the budget is
        cut into word windows).
    overlap : int
        Token budget of trailing prose sentences carried into the next chunk.

    Returns
    -------
    list[str]
        Child chunks in reading order.
    """
    # (text, kind, separator to the previous unit when they share a chunk)
    units: list[tuple[str, str, str]] = []
    for block in split_blocks(text):
        kind = block_kind(block)
        if count_tokens(block) <= budget:
            units.append((block, kind, "\n\n"))
        elif kind in ("prose", "list"):
            joiner = " " if kind == "prose" else "\n"
            for j, atom in enumerate(atoms(block, budget, kind)):
                units.append((atom, kind, "\n\n" if j == 0 else joiner))
        else:
            units.extend(
                (u, kind, "\n\n") for u in split_oversized(block, budget, kind)
            )

    chunks: list[str] = []
    buf = ""
    size = 0
    last_kind = "prose"
    for unit, kind, sep in units:
        n = count_tokens(unit)
        if buf and size + n > budget:
            chunks.append(buf)
            tail = ""
            if last_kind == "prose":
                tail = _overlap_tail(buf.rsplit("\n\n", 1)[-1], overlap)
            buf, size = "", 0
            if tail and count_tokens(tail) + n <= budget:
                buf, size = tail, count_tokens(tail)
        buf = f"{buf}{sep}{unit}" if buf else unit
        size += n
        last_kind = kind
    if buf:
        chunks.append(buf)
    return chunks


def _overlap_tail(block: str, overlap: int) -> str:
    """Trailing whole sentences of ``block`` totalling at most ``overlap`` tokens."""
    if overlap <= 0:
        return ""
    tail: list[str] = []
    size = 0
    for sentence in reversed(sentences(block)):
        n = count_tokens(sentence)
        if size + n > overlap:
            break
        tail.insert(0, sentence)
        size += n
    return " ".join(tail)
