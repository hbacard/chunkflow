# ChunkFlow API reference

ChunkFlow is a parent-child chunking pipeline (chunk → embed → ingest) with
hybrid retrieval on Qdrant, exposed as a CLI (`chunkflow`), as Python modules
and as an MCP server. This document describes the public interface of each
part, the shared data model and the MCP tools.

## Installation

```bash
pdm install                  # Python >=3.12,<3.14
docker compose up -d qdrant  # Qdrant on localhost:6333 (shared by CLI & MCP)
# Optional: full stack (Qdrant + MCP server) with:
docker compose up -d --build
```

Docker is optional for the CLI: `--url ./qdrant_data` runs Qdrant embedded in
the process (see [Qdrant location](#qdrant-location)).

## Environment variables

| Variable | Default | Used by | Description |
|---|---|---|---|
| `EMBEDDING_BASE_URL` | `http://localhost:11434` | embed, search, MCP | OpenAI-compatible endpoint serving `POST /v1/embeddings` |
| `EMBEDDING_API_KEY` | `ollama` | embed, search, MCP | sent as `Authorization: Bearer …` |
| `EMBEDDING_MODEL` | `embeddinggemma-2:440m` | embed, search, MCP | model name; also selects the default prompts |
| `EMBEDDING_QUERY_PREFIX` | auto (see [Prompts](#prompts)) | search, MCP | text prepended to queries |
| `EMBEDDING_DOC_PREFIX` | auto | embed, MCP | text prepended to documents; `{title}` = section title |
| `EMBEDDING_DIM` | `768` | MCP | dense size when the MCP server creates the collection (the CLI infers it from the vectors) |
| `QDRANT_URL` | `http://localhost:6333` | ingest, run, search, MCP | server URL, `:memory:` or a local directory |
| `COLLECTION_NAME` | `docs_rag` | ingest, run, search, MCP | Qdrant collection |
| `CHUNKFLOW_CONTEXTUAL` | `1` | embed, ingest | `0` disables the `file > section` prefix |
| `CHUNKFLOW_LANG` | `en` | chunk, ingest, MCP | ISO 639-1 code: sentence splitting, BM25 language, OCR language |
| `CHUNKFLOW_BM25_LANG` | from `CHUNKFLOW_LANG` | ingest, search, MCP | Snowball language for BM25 (`english`, `french`, …) |
| `CHUNKFLOW_OCR_LANG` | from `CHUNKFLOW_LANG` | chunk | Tesseract languages (`eng`, `fra+eng`, …) |
| `CHUNKFLOW_PDF_OCR` | `0` | chunk | `1` to OCR scanned PDF pages (Tesseract required) |

Values are read from the environment or from a `.env` file (`python-dotenv`).
Changing `CHUNKFLOW_LANG`/`CHUNKFLOW_BM25_LANG`, `CHUNKFLOW_CONTEXTUAL`, the
model or its prompts changes the vectors: re-index afterwards, and run the MCP
server with the same settings.

## CLI

Entry point `chunkflow` (`chunkflow.cli:main`).

Global options (before the command): `-v/--verbose` (debug logs),
`-q/--quiet` (errors only). Logs go to stderr; `search` prints to stdout.

### Shared options

Chunking options (`run`, `chunk`):

| Option | Default | Description |
|---|---|---|
| `--url-mapping` | — | JSON file mapping `source_file` → `source_url` |
| `--parent-tokens` | `2000` | parent budget: the context returned to the LLM |
| `--child-tokens` | `400` | child budget: the unit that is embedded and matched |
| `--overlap` | `50` | max tokens of trailing sentences repeated in the next child |

Qdrant options (`run`, `ingest`, `search`):

| Option | Default | Description |
|---|---|---|
| `--collection` | `$COLLECTION_NAME` or `docs_rag` | collection name |
| `--url` | `$QDRANT_URL` or `http://localhost:6333` | see [Qdrant location](#qdrant-location) |

#### Qdrant location

`--url` / `QDRANT_URL` accepts:

- `http(s)://host:port` — a Qdrant server (Docker, cloud);
- `:memory:` — in-process and discarded at exit (tests, demos);
- any other value — a local directory used by Qdrant's embedded mode (no
  Docker). Payload indexes are not used in this mode; fine for small/medium
  corpora.

### `chunkflow run`

Chunk, embed and ingest in one command, without intermediate files.

| Option | Required | Description |
|---|---|---|
| `--input` | yes | directory (searched recursively) or single file |
| chunking options | no | see above |
| Qdrant options | no | see above |
| `--save-chunks` | no | also write the embedded records to this JSON file |
| `--no-replace` | no | keep old chunks of re-indexed files |

By default, after upserting, the chunks of each re-indexed `source_file` that
are no longer produced are deleted, so edited documents leave no stale chunks.
Exits with status 1 when nothing could be indexed.

```bash
chunkflow run --input docs/
chunkflow run --input report.pdf --url ./qdrant_data --child-tokens 300
```

### `chunkflow search`

Hybrid search (dense + BM25, RRF fusion) returning the best distinct parents.

| Argument | Required | Description |
|---|---|---|
| `query` | yes | natural-language query (positional) |
| `--limit` | no | number of parents (default 5) |
| `--source` | no | restrict to one `source_file` (exact match) |
| `--json` | no | print the raw results (see [Search results](#search-results)) |
| Qdrant options | no | see above |

Without `--json`, each result shows `source_file`, page, heading path, score,
`source_url` and the matched child text (truncated to 400 characters). Prints
`No results.` when the collection is missing or nothing matches.

```bash
chunkflow search "configure the embedding model"
chunkflow search "resolution" --source reports/calib.pdf --limit 3 --json
```

### `chunkflow formats`

Prints the supported document and code/config file types.

### `chunkflow chunk`

Stage 1: parse and split files into parent/child records.

| Option | Required | Description |
|---|---|---|
| `--input` | yes | directory (searched recursively) or single file |
| `--output` | yes | output `chunks.json` |
| chunking options | no | see above |

```bash
chunkflow chunk --input samples --output chunks.json
```

### `chunkflow embed`

Stage 2: embed child records via `POST /v1/embeddings`, in batches of 32.

| Option | Required | Description |
|---|---|---|
| `--input` | yes | input `chunks.json` |
| `--output` | yes | output `embedded_chunks.json` |

```bash
chunkflow embed --input chunks.json --output embedded_chunks.json
```

### `chunkflow ingest`

Stage 3: upsert records into Qdrant.

| Option | Required | Description |
|---|---|---|
| `--input` | yes | input `embedded_chunks.json` |
| Qdrant options | no | see above |
| `--no-replace` | no | keep old chunks of re-ingested files |

```bash
chunkflow ingest --input embedded_chunks.json
```

## File discovery and formats

Files are discovered recursively under `--input`. Directories and files whose
name matches `.*`, `node_modules`, `__pycache__`, `venv`, `env`,
`site-packages`, `dist` or `build` are skipped. A file that fails to parse is
logged (`skipped <file>: …`) and skipped; a file that yields no text is
reported as a warning. `source_file` is the path relative to `--input` (or the
file name when `--input` is a file).

| Format | Extensions | Parser |
|---|---|---|
| Markdown / MDX | `.md` `.markdown` `.mdx` | `parse.markdown_sections` |
| PDF | `.pdf` | `parse._parse_pdf` (PyMuPDF) |
| Word | `.docx` | `formats.parse_docx` |
| PowerPoint | `.pptx` | `formats.parse_pptx` (one section per slide, `page_number` = slide number) |
| Excel | `.xlsx` | `formats.parse_xlsx` (one section per sheet) |
| CSV / TSV | `.csv` `.tsv` | `formats.parse_csv` (delimiter sniffed for `.csv`) |
| LaTeX | `.tex` | `formats.parse_tex` |
| HTML | `.html` `.htm` `.xhtml` | `formats.parse_html` |
| reStructuredText | `.rst` | `formats.parse_rst` |
| Jupyter | `.ipynb` | `formats.parse_ipynb` |
| Plain text | `.txt` `.text` | `formats.parse_text` |
| Code & config | see `chunkflow formats`, plus `Dockerfile` `Containerfile` `Makefile` `Jenkinsfile` | `parse._parse_code` |

Every document format is converted to Markdown first (headings, lists, pipe
tables, fenced code, display math, `![caption](ref)` image references), so all
of them share the same chunking. Unsupported formats are listed in
[`improvements.md`](improvements.md#not-supported-in-the-current-state).

## Data model

### `Section` (`chunkflow.common.records`, dataclass)

| Field | Type | Description |
|---|---|---|
| `text` | `str` | section body, as Markdown |
| `heading_path` | `str` | `" > "`-joined headings, e.g. `"Doc > Installation"` |
| `page_number` | `int \| None` | PDF page (0-based) or slide number; `None` otherwise |
| `source_file` | `str` | file the section comes from |
| `is_code` | `bool` | code unit (kept whole, split at blank lines if too long) |
| `group_sections` | `bool` | may be merged with neighbours into one parent |

### Records (dicts)

Parent record:

```json
{
  "id": "uuid",
  "text": "## Installation\n\nmerged parent text, as Markdown",
  "chunk_type": "parent",
  "source_file": "guide/install.md",
  "source_url": null,
  "page_number": null,
  "heading_path": "Doc > Installation",
  "parent_id": null,
  "token_count": 820
}
```

Child record: same keys with `chunk_type: "child"`, `parent_id` set to its
parent's `id`, a `child_index` (0-based, continuous within the parent), and the
`heading_path` / `page_number` of the section it comes from (a parent can group
several sections; its own `heading_path` is the first section's). After the
embed stage, children also carry `dense_vector`.

Ids are deterministic (SHA-1 of source, heading, page and text, as a UUID):
re-ingesting unchanged text upserts instead of duplicating.

### Search results

`hybrid_query`, `chunkflow search --json` and the MCP `qdrant_find` tool return
parent payloads, best first, with two extra keys:

| Key | Description |
|---|---|
| `score` | RRF fusion score of the best-matching child |
| `matched_text` | text of that child (the passage that matched) |

## Python API

### `chunkflow.chunker.parse`

- `parse_file(path, source_name=None) -> list[Section]` — parse any supported
  file; `source_name` is stored as `source_file` (defaults to the path). Raises
  `ValueError` for unsupported types.
- `is_supported(path) -> bool`.
- `markdown_sections(text, source, group_sections=True, mdx=False) -> list[Section]`
  — section Markdown text (used by every converter).
- `SUPPORTED_SUFFIXES`, `DOC_SUFFIXES`, `CODE_SUFFIXES`, `CODE_FILENAMES`.

### `chunkflow.chunker.formats`

- `parse_<format>(path, source) -> list[Section]` and the `PARSERS` dict
  (suffix → parser).
- Pure converters: `md_table(rows)`, `rst_to_markdown(text)`,
  `tex_to_markdown(text)`, `html_to_markdown(html)`, `docx_to_markdown(path)`,
  `notebook_to_markdown(nb)`.

### `chunkflow.chunker.chunk`

- `chunk_sections(sections, url_map=None, parent_tokens=2000, child_tokens=400,
  overlap_tokens=50) -> list[dict]` — parents followed by their children.
- `split_children(text, budget=400, overlap=50) -> list[str]` — structure-aware
  split of Markdown text.
- Constants `PARENT_TOKENS`, `CHILD_TOKENS`, `CHILD_OVERLAP`.

### `chunkflow.chunker.blocks`

- `split_blocks(text)` — blank-line split that keeps fenced code, `$$…$$` and
  `\begin{…}…\end{…}` atomic.
- `block_kind(block)` — `code`, `table`, `math`, `list` or `prose`.
- `split_oversized(block, budget, kind=None)` — cut a block along its seams
  (table rows with the header repeated, code at blank lines then lines, list
  items, sentences; word windows as a last resort).
- `sentences(text)` — pysbd sentence split in `CHUNKFLOW_LANG`.

### `chunkflow.chunker.__main__`

- `find_files(root, excludes=DEFAULT_EXCLUDES) -> list[Path]`.
- `chunk_path(input_path, url_mapping=None, parent_tokens, child_tokens,
  overlap_tokens, excludes) -> list[dict]` — chunk a directory or file,
  skipping files that fail.
- `load_url_mapping(path) -> dict`.
- `run(input_dir, output, url_mapping=None, parent_tokens, child_tokens,
  overlap_tokens)` — Stage 1 to JSON.

### `chunkflow.embedder.embed`

- `make_client() -> httpx.Client`.
- `prompts(model=None) -> (query_prefix, doc_prefix)` — see [Prompts](#prompts).
- `document_input(record) -> str` — exact string embedded for a child
  (document prompt + `contextual_text`).
- `embed_query(client, query) -> list[float]` — query prompt + query.
- `embed_records(records, client) -> list[dict]` — add `dense_vector` to
  children, batches of `BATCH_SIZE` (32).
- `run(input_path, output_path)` — Stage 2 to JSON.

Requests are retried up to 4 times with exponential backoff (1, 2, 4, 8 s) on
transport errors and HTTP 408/429/500/502/503/504.

#### Prompts

| Model name contains | Query prefix | Document prefix |
|---|---|---|
| `embeddinggemma` | `task: search result \| query: ` | `title: {title} \| text: ` |
| `nomic-embed` | `search_query: ` | `search_document: ` |
| `e5-` | `query: ` | `passage: ` |
| `bge-m3` | — | — |
| `bge`, `mxbai-embed`, `arctic-embed` | `Represent this sentence for searching relevant passages: ` | — |
| `qwen3-embedding` | `Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery: ` | — |

`EMBEDDING_QUERY_PREFIX` / `EMBEDDING_DOC_PREFIX` override these, even when set
to an empty string. Unknown models get no prefix.

### `chunkflow.common`

- `records.contextual_text(record) -> str` — `"<source_file> > <heading_path>\n\n<text>"`
  (bare text when `CHUNKFLOW_CONTEXTUAL=0`); used for dense and BM25.
- `records.parent_record(...)`, `records.child_record(parent, text, index,
  token_count, heading_path=None, page_number=None)`.
- `tokens.count_tokens(text)`, `tokens.encode(text)` — tiktoken `cl100k_base`,
  special tokens treated as text; regex approximation when tiktoken's encoding
  cannot be loaded (offline).
- `qdrant.make_qdrant(url) -> AsyncQdrantClient`.
- `lang.lang()`, `lang.bm25_language()`, `lang.ocr_language()`.

### `chunkflow.ingester.ingest`

- `ingest(records, client, collection, dim, replace=False)` — create/upgrade
  the collection, upsert in batches below 8 MiB, optionally delete stale chunks.
- `run(input_path, collection, url, replace=True)` — Stage 3 from JSON.
- `delete_stale(client, collection, records)` — delete points of the records'
  `source_file`s whose id is not in `records`.
- `delete_sources(client, collection, sources)` — delete every point of the
  given `source_file`s.
- `infer_dim(records) -> int`.

Collection layout: named dense vector `dense` (COSINE, `dim`) and sparse vector
`sparse` with the **IDF modifier** (BM25 via fastembed `Qdrant/bm25`, computed
client-side on `contextual_text`). Children carry both vectors; parents carry
none and are only fetched by id. Keyword payload indexes on `chunk_type`,
`parent_id`, `source_file` and `source` (server mode). Collections created by
older versions get the IDF modifier and indexes on the next ingest.

### `chunkflow.ingester.retrieve`

- `hybrid_query(client, collection, query_text, query_vector, top_k=10,
  prefetch_k=None, source=None) -> list[dict]` — RRF fusion of dense and BM25
  prefetches (`prefetch_k` defaults to `max(50, 5 * top_k)`) over children,
  grouped by `parent_id` so `top_k` distinct parents are returned, with `score`
  and `matched_text`. `source` filters on `source_file` (or the legacy `source`
  key) server-side.

## MCP server (`mcp/server.py`)

Streamable-HTTP MCP server (default `0.0.0.0:8001`, endpoint `/mcp`; override
with `MCP_HOST` / `MCP_PORT`) backed by the collection `COLLECTION_NAME` at
`QDRANT_URL`. It has no authentication: keep it on a trusted network.

### `qdrant_store(text, source="", page=None, metadata=None, heading="") -> str`

Chunk `text` exactly like the CLI (one section with `heading` and `page`), embed
it and upsert it with the same payload schema (`source` is stored as
`source_file`). Extra `metadata` keys are added to every record without
overriding the standard ones. Ids are deterministic, so storing the same text
twice does not duplicate it. Returns the number of parents/children stored.

### `qdrant_find(query, source=None, limit=5) -> list[dict]`

Hybrid search; returns up to `limit` parent payloads with `score` and
`matched_text` (see [Search results](#search-results)). `source` filters on
`source_file`. Returns `[]` when the collection does not exist.

```bash
docker compose up -d --build   # start Qdrant + MCP server
# Point an MCP client at http://<host>:8001/mcp
```
