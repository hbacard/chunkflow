# Changelog

All notable changes to ChunkFlow are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-23

**Re-index your documents after upgrading.** Collections made with an earlier
version lack the code blocks of Markdown files, and vectors are computed
differently. Use a new collection: `chunkflow run --input docs --collection docs_v2`.

### Added
- `chunkflow run` (chunk + embed + ingest in one command), `chunkflow search`
  and `chunkflow formats`; `--url` accepts a local directory (Qdrant embedded
  mode, no Docker) or `:memory:`.
- New formats: `.txt`, `.rst`, `.tex`, `.html`, `.docx`, `.pptx`, `.xlsx`,
  `.csv`/`.tsv`, `.ipynb`, more code/config types, `Dockerfile`/`Makefile`.
- Structure-aware chunking: code fences, tables and math are never cut; oversized
  tables are split by rows with the header repeated; children carry their own
  section heading; configurable `--child-tokens/--parent-tokens/--overlap`.
- PDF: tables as Markdown, figures with captions, two-column reading order,
  optional OCR of scanned pages (`CHUNKFLOW_PDF_OCR=1`).
- Contextual embeddings (`file > section` prefix) and model-aware query/document
  prompts; retries on transient embedding errors.
- `CHUNKFLOW_LANG` for sentence splitting, BM25 stemming and OCR language.
- Re-indexing removes stale chunks of edited files.
- `EMBEDDING_API_KEY` for embedding servers that need a key.
- `chunk` now supports `.mdx` and source-code files (Python, C/C++, Java, JS/TS,
  Rust, Go, Ruby, PHP, shell, Julia, Kotlin, Swift). Code files are kept as whole
  semantic units: a parent holds the entire file and children are the top-level
  functions/classes (Python via AST line ranges; other languages as one whole
  chunk).
- `.md` and `.mdx` sections merge into larger token-bounded parents (like PDF
  pages) instead of each heading section becoming a tiny parent.

### Fixed
- BM25 sparse vectors now use Qdrant's IDF modifier (existing collections are
  upgraded on next ingest); keyword payload indexes are created.
- Search returns `top_k` *distinct* parents (grouping by `parent_id`) with
  `score` and `matched_text`; the `source` filter now matches `source_file`.
- Markdown code blocks were silently dropped and tables flattened.
- Point ids are valid UUIDs: Qdrant rejected the previous ones.
- Large upserts are sent in batches, below Qdrant's 32 MiB request limit.
- The MCP container starts under its non-root user, and Compose passes
  `COLLECTION_NAME` to it.
- Children of merged sections were labelled with the first section's heading.
- MCP `qdrant_store` uses the pipeline chunking and payload schema.
- Text containing special tokens (`<|endoftext|>`) no longer crashes chunking;
  token counting works offline.
- `chunk` now recurses into subdirectories of the input directory instead of
  only the top level.
- Recorded `source_file` is the path relative to the input directory, never an
  absolute path (avoids leaking system tree structure and disambiguates
  same-name files in different subdirectories).

## [0.2.1] - 2026-11-18

### Added
- `aidecl.yaml` — AI declaration for the OpenCode coding agent.
- Locked dependency files (`pdm.lock`, `uv.lock`) now tracked for reproducible
  installs.

### Changed
- README reframed around three-stage CLI ingestion and agentic RAG via the MCP
  server, deployed as a container alongside Qdrant.
- Email address normalization in `AUTHORS`, `CITATION.cff`, `codemeta.json`.

### Fixed
- Audit findings: retrieval/ID handling, dependency cleanup, and hardening in
  the chunker, embedder, ingester, and MCP server.

## [0.2.0] - 2026-11-15

### Added
- FAIR metadata: `CITATION.cff`, `codemeta.json`, `.zenodo.json`, `AUTHORS`.
- Community & governance files: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
  `SECURITY.md`, `CODEOWNERS`, issue templates, PR template.
- CI/CD: GitHub Actions workflow (lint + tests with coverage across Python
  3.12/3.13), Dependabot for dependency updates.
- Quality gates: `pytest-cov` coverage with a regression floor, `ruff` format
  enforcement, `.editorconfig`, optional pre-commit hooks (see
  `.pre-commit-config.yaml`).
- Docs: `docs/api.md` API reference, `REPRODUCIBILITY.md`, `SUSTAINABILITY.md`.

### Changed
- License metadata aligned to Apache-2.0 (SPDX) in `pyproject.toml`; keywords
  and classifiers added.

## [0.1.0] - 2026-11-14

### Added
- 3-stage parent-child chunking pipeline.
  - **Stage 1 (chunk)**: parse Markdown/PDF into sections (`chunker/`) and
    produce parent + child records in `chunks.json`.
  - **Stage 2 (embed)**: embed child texts via an OpenAI-compatible
    `/v1/embeddings` endpoint (`embedder/`).
  - **Stage 3 (ingest)**: upsert records into Qdrant with hybrid dense + BM25
    sparse vectors; parents stored once with zero vectors (`ingester/`).
- CLI entry point `chunkflow {chunk|embed|ingest}`.
- MCP server (`mcp/server.py`) exposing `qdrant_store` and `qdrant_find` tools
  over streamable HTTP.
- Hybrid retrieval with Reciprocal Rank Fusion (`ingester/retrieve.py`).
- Docker support: `Dockerfile`, `docker-compose.yml` (Qdrant + MCP server),
  smoke test script `scripts/smoke_test.sh`.
- Test suite (pytest) covering chunking, embedding and ingestion.

[Unreleased]: https://github.com/hbacard/chunkflow/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/hbacard/chunkflow/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/hbacard/chunkflow/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/hbacard/chunkflow/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hbacard/chunkflow/releases/tag/v0.1.0
