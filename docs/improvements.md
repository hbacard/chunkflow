# Retrieval & format review

This document records the December 2026 review of ChunkFlow: what was changed to
make ingestion simpler and retrieval sharper, which documents are still not
handled, and the roadmap for hard content (tables, equations, figures).

## 1. What was changed

| Branch | Problem found | Change |
|---|---|---|
| `fix/tokenizer-robustness` | `<\|endoftext\|>` in a document crashed tiktoken; no tokenizer offline | central `common/tokens.py`, special tokens as text, regex fallback when the encoding cannot be downloaded |
| `fix/retrieval-correctness` | sparse vectors created **without the IDF modifier** (BM25 degraded to term frequency); `source` filter used a key the CLI never writes; `limit=top_k` on children returned fewer than `top_k` parents; parents stored zero vectors in the HNSW graph; MCP `qdrant_store` used another payload schema and no chunking | IDF modifier (auto-upgrade of existing collections), keyword payload indexes, `query_points_groups(group_by="parent_id")`, vector-less parents, `score` + `matched_text` in results, MCP store goes through the pipeline |
| `feat/contextual-embeddings` | children embedded without any context; asymmetric models used without their query/document prompts; no retry | `file > section path` prefix for dense and BM25, prompt table per model family (overridable), exponential backoff on 429/5xx |
| `feat/structure-aware-chunking` | **Markdown code fences were dropped**, tables flattened into one line, children up to 1000 tokens, a child of section B labelled with section A's heading | verbatim block extraction, atomic code/table/math blocks, seam-aware splitting (rows with header, code at blank lines, list items, sentences), 400-token children with 50-token overlap, per-section headings |
| `feat/more-formats` | only `.md/.mdx/.pdf` + code | txt, rst, tex, html, docx, pptx, xlsx, csv/tsv, ipynb, config files; stdlib-only Office readers |
| `feat/pdf-tables-figures` | PDF tables interleaved cell by cell, images ignored, two-column pages mixed, scanned PDFs silently empty | `find_tables()` → Markdown, figure refs merged with captions, column-aware order, OCR opt-in + warning |
| `feat/simple-cli` | 3 commands + 2 JSON files to index anything; one bad file aborted the run; `.venv`/`.git` indexed; re-indexing left stale chunks | `run`, `search`, `formats`; embedded Qdrant (`--url ./dir`); skip lists; stale-chunk deletion; inferred dimension |
| `feat/multilingual` | English-only sentence splitting and BM25 stemming | `CHUNKFLOW_LANG` for pysbd, BM25 (snowball) and Tesseract |

**Re-index after upgrading**: vectors change (context prefix, prompts, smaller
children). Run `chunkflow run --input <docs>` again; stale chunks are removed.

## 2. Format support

### Supported

See the table in the [README](../README.md#supported-formats).

### Not supported in the current state

| Format | Why / workaround | Effort to add |
|---|---|---|
| `.doc`, `.ppt`, `.xls` (binary Office 97-2003) | not ZIP/XML; convert with `soffice --headless --convert-to docx` | low (shell out to LibreOffice when available) |
| `.odt`, `.odp`, `.ods` (OpenDocument) | ZIP + `content.xml`, different schema | low-medium (same approach as OOXML) |
| `.rtf` | needs a parser (`striprtf`) | low |
| `.epub` | ZIP of XHTML: could reuse the HTML converter chapter by chapter | low |
| `.eml`, `.msg`, `.mbox` | e-mail headers + MIME parts + attachments (recursive) | medium |
| Images (`.png`, `.jpg`, `.tiff`, `.svg`) | no text without OCR/VLM | medium (OCR) to high (VLM captions) |
| Audio / video | needs speech-to-text (Whisper) and timestamps as "pages" | medium |
| `.json`, `.jsonl`, `.xml` data | deliberately excluded (data dumps, including `chunks.json`, would pollute the index) | per-schema mapping needed |
| `.adoc`, `.org`, wiki markup, Typst `.typ` | heading syntaxes not parsed (still indexable if renamed `.txt`) | low each |
| `.bib` | could enrich citations in `.tex` | low |
| Password-protected / DRM PDFs | PyMuPDF can open with a password, not exposed | low |
| Scanned PDFs without Tesseract | text layer missing; a warning lists the pages | install Tesseract + language packs |

Known limits inside supported formats: Word/PowerPoint **charts and SmartArt**
(their data lives in separate XML parts), Excel **merged cells / multi-row
headers / formulas without cached value**, LaTeX `\newcommand` macros and
`\input` (each included file is indexed on its own), HTML pages that need
JavaScript to render, PDF **vector plots** (drawn as paths, not images) and
**equations** (extracted as garbled Unicode).

## 3. Roadmap for hard content

### Tables

Done: tables are Markdown in every format, never cut, split by rows with the
header repeated; PDF cells are removed from the text flow.

Next steps, by expected gain:

1. **Table summaries for the dense vector.** Embedding a pipe table works poorly
   (numbers and pipes dominate). Generate a one-paragraph description with an
   LLM at chunk time ("resolution vs. beam energy for runs 1-3, 10-100 GeV") and
   embed *description + header*, while the payload keeps the full table.
2. **Row linearisation for lookups**: also index rows as `Energy=10 GeV;
   Resolution=3.2 %` so BM25 and dense both hit exact cell values.
3. **Structured payload** (`table_json`) so an agent can filter or compute
   (text-to-SQL / pandas) instead of reading Markdown.
4. **Borderless PDF tables**: `find_tables(strategy="text")` as a second pass,
   or a layout model (Docling, Marker, Table Transformer) for complex reports.
5. Merged cells, multi-row headers and very wide tables (split by columns,
   repeating the key column).

### Equations (LaTeX)

Done: `.tex` sources keep equations verbatim as atomic blocks; Markdown `$$`
blocks are atomic; DOCX OMML is kept as text.

Next steps:

1. **Prefer sources over PDFs** (arXiv / internal notes ship `.tex`): map a PDF
   to its source when both exist.
2. **Math OCR for PDFs**: PyMuPDF returns equations as broken Unicode. Use a
   formula recogniser (Docling formula enrichment, Marker/texify, Nougat,
   pix2tex) on equation regions to recover LaTeX.
3. **Normalise LaTeX for BM25** (expand `\newcommand`, drop `\left`/`\right`,
   spacing commands) so `\Delta m^2` written two ways still matches.
4. **Verbalise key equations** (LLM, at chunk time) and embed the sentence
   alongside the LaTeX: dense models understand "oscillation probability as a
   function of L/E" far better than `\sin^2(\Delta m^2 L/4E)`.
5. Resolve `\input`/`\include` into one document and attach `.bib` entries to
   `\cite` keys.

### Figures, charts, images

Done: figures become `![caption](page-N-image-K)` references merged with their
"Figure N" caption (PDF), alt text is kept (DOCX, PPTX, HTML, Markdown),
scanned pages can be OCRed.

Next steps:

1. **Extract images to disk** (`doc.extract_image(xref)`) and store the path in
   the payload so agents can show or re-read them.
2. **VLM captions**: describe each figure with a vision model and embed the
   description; for charts ask for the underlying data (chart-to-table) so
   values become searchable.
3. **Vector graphics**: plots drawn as PDF paths are invisible today; cluster
   `page.get_drawings()` regions, render them to PNG and treat them as figures.
4. **OCR text inside images** (axis labels, diagrams) with Tesseract.
5. **Page-image retrieval** (ColPali / ColQwen) as an extra multivector space in
   Qdrant for visually rich documents (slides, posters, scanned forms).
6. Notebooks: keep `image/png` outputs as figures with the cell code as context.

## 4. Retrieval roadmap

1. **Evaluation set first**: 50-100 real questions with the expected source and
   section; measure recall@k and MRR with `chunkflow search --json`. Every
   setting below (child size, prompts, reranker) should be tuned against it.
2. **Reranking**: re-score the top 30-50 children with a cross-encoder
   (e.g. `BAAI/bge-reranker-v2-m3` through fastembed's `TextCrossEncoder`) before
   grouping by parent — typically the largest single gain after hybrid search.
3. **Multi-granularity**: also embed whole parents/sections (and a per-document
   summary) in separate named vectors; query at the right level.
4. **Query handling**: optional query rewriting / HyDE for vague questions;
   filters on `source_file` prefix (directory scoping) via a text index.
5. **Diversity**: MMR or max-N parents per document so one long document does not
   fill all results.
6. **Ops**: incremental indexing by file hash (skip unchanged files), MCP tool to
   delete a source, authentication on the MCP server, 1-based page numbers in
   payloads (currently 0-based, as before this review).
