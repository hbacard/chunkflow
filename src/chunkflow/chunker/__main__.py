"""Stage 1 runner: parse every supported file under a path and write chunk records."""

import fnmatch
import json
import logging
from pathlib import Path

from chunkflow.chunker.chunk import (
    CHILD_OVERLAP,
    CHILD_TOKENS,
    PARENT_TOKENS,
    chunk_sections,
)
from chunkflow.chunker.parse import is_supported, parse_file

log = logging.getLogger(__name__)

# directories never worth indexing (VCS, virtualenvs, caches, dependencies)
DEFAULT_EXCLUDES = (
    ".*",
    "node_modules",
    "__pycache__",
    "venv",
    "env",
    "site-packages",
    "dist",
    "build",
)


def find_files(root: Path, excludes: tuple[str, ...] = DEFAULT_EXCLUDES) -> list[Path]:
    """List supported files under ``root`` (or ``root`` itself if it is a file).

    Directories whose name matches one of ``excludes`` (glob patterns) are
    skipped, as are files matching them.
    """
    if root.is_file():
        return [root] if is_supported(root) else []
    out: list[Path] = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).parts
        if any(fnmatch.fnmatch(part, pat) for part in rel for pat in excludes):
            continue
        if p.is_file() and is_supported(p):
            out.append(p)
    return out


def chunk_path(
    input_path: str,
    url_mapping: dict[str, str] | None = None,
    parent_tokens: int = PARENT_TOKENS,
    child_tokens: int = CHILD_TOKENS,
    overlap_tokens: int = CHILD_OVERLAP,
    excludes: tuple[str, ...] = DEFAULT_EXCLUDES,
) -> list[dict]:
    """Chunk every supported file under ``input_path`` and return the records.

    A file that fails to parse is logged and skipped instead of aborting the run.
    """
    root = Path(input_path)
    files = find_files(root, excludes)
    base = root.parent if root.is_file() else root
    records: list[dict] = []
    failed = 0
    for p in files:
        rel = p.relative_to(base).as_posix()
        try:
            recs = chunk_sections(
                parse_file(p, rel),
                url_mapping,
                parent_tokens=parent_tokens,
                child_tokens=child_tokens,
                overlap_tokens=overlap_tokens,
            )
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the run
            failed += 1
            log.error("skipped %s: %s: %s", rel, type(exc).__name__, exc)
            continue
        if not recs:
            log.warning("no text extracted from %s", rel)
        records.extend(recs)
    n_children = sum(r["chunk_type"] == "child" for r in records)
    log.info(
        "chunked %d file(s) (%d failed): %d parents, %d children",
        len(files) - failed,
        failed,
        len(records) - n_children,
        n_children,
    )
    return records


def load_url_mapping(path: str | None) -> dict[str, str]:
    """Load an optional JSON ``source_file -> source_url`` mapping."""
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def run(
    input_dir: str,
    output: str,
    url_mapping: str | None = None,
    parent_tokens: int = PARENT_TOKENS,
    child_tokens: int = CHILD_TOKENS,
    overlap_tokens: int = CHILD_OVERLAP,
) -> None:
    """Chunk every supported file in ``input_dir`` and write the records to JSON.

    Parameters
    ----------
    input_dir : str
        Directory (or single file) to chunk.
    output : str
        Path of the chunks.json file to write.
    url_mapping : str | None
        Optional path to a JSON file mapping source_file -> source_url.
    parent_tokens, child_tokens, overlap_tokens : int
        Chunk size budgets (see :func:`chunk_sections`).
    """
    records = chunk_path(
        input_dir,
        load_url_mapping(url_mapping),
        parent_tokens,
        child_tokens,
        overlap_tokens,
    )
    Path(output).write_text(
        json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8"
    )
