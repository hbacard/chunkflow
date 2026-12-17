"""Command-line entrypoint for chunkflow.

One-shot usage::

    chunkflow run --input docs/            # chunk + embed + ingest
    chunkflow search "how do I install?"   # hybrid search, prints parents

The three stages stay available separately (``chunk`` / ``embed`` / ``ingest``)
with JSON files between them, for debugging or offline embedding.
"""

import argparse
import asyncio
import json
import logging
import os
import sys

from dotenv import load_dotenv

load_dotenv()

COLLECTION_NAME = os.environ.get("COLLECTION_NAME", "docs_rag")
QDRANT_URL = os.environ.get("QDRANT_URL", "http://localhost:6333")


def _add_chunk_options(p: argparse.ArgumentParser) -> None:
    from chunkflow.chunker.chunk import CHILD_OVERLAP, CHILD_TOKENS, PARENT_TOKENS

    p.add_argument(
        "--url-mapping",
        default=None,
        help="JSON file mapping source_file -> source_url",
    )
    p.add_argument(
        "--parent-tokens",
        type=int,
        default=PARENT_TOKENS,
        help=f"parent size, the context returned to the LLM (default {PARENT_TOKENS})",
    )
    p.add_argument(
        "--child-tokens",
        type=int,
        default=CHILD_TOKENS,
        help=f"child size, the unit embedded and matched (default {CHILD_TOKENS})",
    )
    p.add_argument(
        "--overlap",
        type=int,
        default=CHILD_OVERLAP,
        help=f"sentence overlap between children, in tokens (default {CHILD_OVERLAP})",
    )


def _add_qdrant_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--collection", default=COLLECTION_NAME, help="Qdrant collection")
    p.add_argument(
        "--url",
        default=QDRANT_URL,
        help="Qdrant server URL, or a local directory for embedded mode (no Docker)",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser (exposed for tests and docs)."""
    parser = argparse.ArgumentParser(
        prog="chunkflow", description="Parent-child chunking + hybrid RAG on Qdrant"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logs")
    parser.add_argument("-q", "--quiet", action="store_true", help="errors only")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="chunk + embed + ingest in one command")
    p_run.add_argument("--input", required=True, help="directory or file to index")
    _add_chunk_options(p_run)
    _add_qdrant_options(p_run)
    p_run.add_argument(
        "--save-chunks", default=None, help="also write the embedded records to JSON"
    )
    p_run.add_argument(
        "--no-replace",
        action="store_true",
        help="keep old chunks of re-indexed files (default: remove them)",
    )
    p_run.set_defaults(run=_run_all)

    p_search = sub.add_parser("search", help="hybrid search the collection")
    p_search.add_argument("query", help="natural-language query")
    p_search.add_argument("--limit", type=int, default=5, help="number of results")
    p_search.add_argument("--source", default=None, help="restrict to a source_file")
    p_search.add_argument("--json", action="store_true", help="print raw JSON")
    _add_qdrant_options(p_search)
    p_search.set_defaults(run=_run_search)

    p_formats = sub.add_parser("formats", help="list supported file types")
    p_formats.set_defaults(run=_run_formats)

    p_chunk = sub.add_parser(
        "chunk", help="Stage 1: split docs into parent/child chunks"
    )
    p_chunk.add_argument("--input", required=True, help="directory or file to chunk")
    p_chunk.add_argument("--output", required=True, help="output chunks.json path")
    _add_chunk_options(p_chunk)
    p_chunk.set_defaults(run=_run_chunk)

    p_embed = sub.add_parser("embed", help="Stage 2: embed child chunks")
    p_embed.add_argument("--input", required=True, help="input chunks.json path")
    p_embed.add_argument(
        "--output", required=True, help="output embedded_chunks.json path"
    )
    p_embed.set_defaults(run=_run_embed)

    p_ingest = sub.add_parser("ingest", help="Stage 3: upsert into Qdrant")
    p_ingest.add_argument(
        "--input", required=True, help="input embedded_chunks.json path"
    )
    _add_qdrant_options(p_ingest)
    p_ingest.add_argument(
        "--no-replace",
        action="store_true",
        help="keep old chunks of re-ingested files (default: remove them)",
    )
    p_ingest.set_defaults(run=_run_ingest)
    return parser


def main(argv=None) -> None:
    """Parse CLI arguments and dispatch to the matching command.

    Parameters
    ----------
    argv : list[str] | None
        Optional argument list; defaults to ``sys.argv[1:]``.
    """
    args = build_parser().parse_args(argv)
    level = (
        logging.DEBUG if args.verbose else logging.ERROR if args.quiet else logging.INFO
    )
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))
    args.run(args)


def _chunk_kwargs(args) -> dict:
    return {
        "parent_tokens": args.parent_tokens,
        "child_tokens": args.child_tokens,
        "overlap_tokens": args.overlap,
    }


def _run_chunk(args) -> None:
    """Run the chunk stage (Stage 1) from parsed CLI args."""
    from chunkflow.chunker.__main__ import run

    run(
        input_dir=args.input,
        output=args.output,
        url_mapping=args.url_mapping,
        **_chunk_kwargs(args),
    )


def _run_embed(args) -> None:
    """Run the embed stage (Stage 2) from parsed CLI args."""
    from chunkflow.embedder.embed import run

    run(input_path=args.input, output_path=args.output)


def _run_ingest(args) -> None:
    """Run the ingest stage (Stage 3) from parsed CLI args."""
    from chunkflow.ingester.ingest import run

    asyncio.run(
        run(
            input_path=args.input,
            collection=args.collection,
            url=args.url,
            replace=not args.no_replace,
        )
    )


def _run_all(args) -> None:
    """chunk -> embed -> ingest without intermediate files."""
    from pathlib import Path

    from chunkflow.chunker.__main__ import chunk_path, load_url_mapping
    from chunkflow.common.qdrant import make_qdrant
    from chunkflow.embedder.embed import embed_records, make_client
    from chunkflow.ingester.ingest import infer_dim, ingest

    records = chunk_path(
        args.input, load_url_mapping(args.url_mapping), **_chunk_kwargs(args)
    )
    if not records:
        logging.getLogger("chunkflow").error("nothing to index in %s", args.input)
        sys.exit(1)
    with make_client() as client:
        embed_records(records, client)
    if args.save_chunks:
        Path(args.save_chunks).write_text(
            json.dumps(records, ensure_ascii=False), encoding="utf-8"
        )

    async def _ingest() -> None:
        qdrant = make_qdrant(args.url)
        try:
            await ingest(
                records,
                qdrant,
                args.collection,
                infer_dim(records),
                replace=not args.no_replace,
            )
        finally:
            await qdrant.close()

    asyncio.run(_ingest())
    logging.getLogger("chunkflow").info(
        "indexed %d records into '%s'", len(records), args.collection
    )


def format_results(results: list[dict], width: int = 400) -> str:
    """Human-readable rendering of search results."""
    lines = []
    for i, r in enumerate(results, start=1):
        where = r.get("source_file") or r.get("source") or "?"
        if r.get("page_number") is not None:
            where += f" p.{r['page_number']}"
        if r.get("heading_path"):
            where += f" — {r['heading_path']}"
        lines.append(f"[{i}] {where}  (score {r.get('score', 0):.3f})")
        if r.get("source_url"):
            lines.append(f"    {r['source_url']}")
        snippet = " ".join((r.get("matched_text") or r.get("text", "")).split())
        lines.append("    " + (snippet[:width] + ("…" if len(snippet) > width else "")))
        lines.append("")
    return "\n".join(lines) if lines else "No results."


def _run_search(args) -> None:
    """Hybrid-search the collection and print the matching parents."""
    from chunkflow.common.qdrant import make_qdrant
    from chunkflow.embedder.embed import embed_query, make_client
    from chunkflow.ingester.retrieve import hybrid_query

    with make_client() as client:
        vector = embed_query(client, args.query)

    async def _search() -> list[dict]:
        qdrant = make_qdrant(args.url)
        try:
            if not await qdrant.collection_exists(args.collection):
                return []
            return await hybrid_query(
                qdrant,
                args.collection,
                args.query,
                vector,
                top_k=args.limit,
                source=args.source,
            )
        finally:
            await qdrant.close()

    results = asyncio.run(_search())
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        print(format_results(results))


def _run_formats(args) -> None:
    """Print supported file types."""
    from chunkflow.chunker.formats import PARSERS
    from chunkflow.chunker.parse import CODE_FILENAMES, CODE_SUFFIXES

    docs = sorted({".md", ".mdx", ".markdown", ".pdf", *PARSERS})
    print("Documents:", " ".join(docs))
    print("Code/config:", " ".join(sorted(CODE_SUFFIXES)), *sorted(CODE_FILENAMES))


if __name__ == "__main__":
    main()
