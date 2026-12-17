"""Structure-aware splitting of Markdown-like text into atomic blocks.

Every parser emits section text as Markdown: prose paragraphs, lists, fenced
code, pipe tables and display math separated by blank lines. This module splits
such text back into blocks *without ever cutting inside* a fenced code block, a
table or a math environment, and knows how to cut an oversized block along its
natural seams (table rows with the header repeated, code lines at blank-line
boundaries, list items, sentences).
"""

import os
import re
from functools import lru_cache

from pysbd import Segmenter

from chunkflow.common.tokens import count_tokens

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_BEGIN = re.compile(r"^\s*\\begin\{([^}]+)\}")
_LIST_ITEM = re.compile(r"^\s{0,3}([-*+]|\d+[.)])\s+")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


@lru_cache(maxsize=8)
def _segmenter(lang: str) -> Segmenter:
    try:
        return Segmenter(language=lang, clean=False)
    except ValueError:  # unsupported language code
        return Segmenter(language="en", clean=False)


def sentences(text: str) -> list[str]:
    """Sentence-split ``text`` (language from ``CHUNKFLOW_LANG``, default en)."""
    seg = _segmenter(os.environ.get("CHUNKFLOW_LANG", "en"))
    return [s.strip() for s in seg.segment(text) if s.strip()]


def split_blocks(text: str) -> list[str]:
    """Split Markdown text on blank lines, keeping code/math/tables atomic."""
    blocks: list[str] = []
    buf: list[str] = []
    fence: str | None = None
    env: str | None = None
    in_dollars = False

    def flush() -> None:
        if any(line.strip() for line in buf):
            blocks.append("\n".join(buf).strip("\n"))
        buf.clear()

    for line in text.split("\n"):
        stripped = line.strip()
        if fence is not None:
            buf.append(line)
            if stripped.startswith(fence):
                fence = None
            continue
        if env is not None:
            buf.append(line)
            if stripped.startswith(f"\\end{{{env}}}"):
                env = None
            continue
        if in_dollars:
            buf.append(line)
            if stripped.endswith("$$"):
                in_dollars = False
            continue
        if m := _FENCE.match(line):
            flush()
            fence = m.group(1)[0] * len(m.group(1))
            buf.append(line)
            continue
        if (m := _BEGIN.match(line)) and f"\\end{{{m.group(1)}}}" not in line:
            env = m.group(1)
            buf.append(line)
            continue
        if stripped.startswith("$$") and (
            stripped == "$$" or not stripped[2:].endswith("$$")
        ):
            in_dollars = True
            buf.append(line)
            continue
        if not stripped:
            flush()
            continue
        buf.append(line)
    flush()
    return blocks


def block_kind(block: str) -> str:
    """Classify a block: ``code``, ``table``, ``math``, ``list`` or ``prose``."""
    lines = block.split("\n")
    first = lines[0].strip()
    if _FENCE.match(lines[0]):
        return "code"
    if first.startswith("$$") or _BEGIN.match(first):
        return "math"
    if len(lines) >= 2 and "|" in lines[0] and _TABLE_SEP.match(lines[1]):
        return "table"
    if _LIST_ITEM.match(lines[0]) and len(lines) > 1:
        return "list"
    return "prose"


def _pack(units: list[str], budget: int, sep: str) -> list[str]:
    """Greedily pack ``units`` into strings of at most ``budget`` tokens."""
    out: list[str] = []
    buf: list[str] = []
    size = 0
    for unit in units:
        n = count_tokens(unit)
        if buf and size + n > budget:
            out.append(sep.join(buf))
            buf, size = [], 0
        buf.append(unit)
        size += n
    if buf:
        out.append(sep.join(buf))
    return out


def _hard_split(text: str, budget: int) -> list[str]:
    """Last resort: cut a single overlong run-on into word windows."""
    words = text.split()
    return _pack(words, budget, " ") if len(words) > 1 else [text]


def _split_table(block: str, budget: int) -> list[str]:
    lines = block.split("\n")
    header, rows = lines[:2], lines[2:]
    head = "\n".join(header)
    room = max(budget - count_tokens(head), budget // 4)
    return [f"{head}\n{body}" for body in _pack(rows, room, "\n")] or [block]


def _split_code(block: str, budget: int) -> list[str]:
    lines = block.split("\n")
    opener = closer = ""
    if _FENCE.match(lines[0]):
        opener = lines[0]
        closer = lines[-1] if len(lines) > 1 and _FENCE.match(lines[-1]) else ""
        lines = lines[1 : len(lines) - 1 if closer else len(lines)]
    # prefer cutting at blank lines (between functions/paragraphs of code)
    groups: list[str] = []
    cur: list[str] = []
    for line in lines:
        if not line.strip() and cur:
            groups.append("\n".join(cur))
            cur = []
        else:
            cur.append(line)
    if cur:
        groups.append("\n".join(cur))
    pieces: list[str] = []
    for g in groups:
        if count_tokens(g) > budget:
            pieces.extend(_pack(g.split("\n"), budget, "\n"))
        else:
            pieces.append(g)
    packed = _pack(pieces, budget, "\n\n")
    if opener:
        packed = [f"{opener}\n{p}\n{closer or opener[:3]}" for p in packed]
    return packed


def split_oversized(block: str, budget: int, kind: str | None = None) -> list[str]:
    """Cut one block larger than ``budget`` along its natural seams."""
    kind = kind or block_kind(block)
    if kind == "table":
        return _split_table(block, budget)
    if kind in ("code", "math"):
        return _split_code(block, budget)
    if kind == "list":
        return _pack(atoms(block, budget, kind), budget, "\n")
    return _pack(atoms(block, budget, kind), budget, " ")


def atoms(block: str, budget: int, kind: str = "prose") -> list[str]:
    """Smallest meaningful units of a prose/list block, each within ``budget``.

    Prose yields sentences, lists yield items (with their continuation lines);
    a unit still longer than ``budget`` is cut into word windows.
    """
    if kind == "list":
        items: list[str] = []
        for line in block.split("\n"):
            if _LIST_ITEM.match(line) or not items:
                items.append(line)
            else:
                items[-1] += "\n" + line
        return [u for it in items for u in _fit(it, budget)]
    return [u for s in sentences(block) for u in _fit(s, budget)]


def _fit(unit: str, budget: int) -> list[str]:
    return [unit] if count_tokens(unit) <= budget else _hard_split(unit, budget)
