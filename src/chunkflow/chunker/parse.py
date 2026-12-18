"""File parsing: turn documents and code into ordered Section objects with heading paths.

Logic flow:
    - Markdown: walk CommonMark tokens; every heading starts a new section and builds
      a " > "-joined heading path; body inline tokens accumulate until the next heading.
    - PDF: extract text blocks per page, drop page numbers/repeated headers, use font
      size to detect headings and reconstruct the same section/heading structure.
    - Code: for Python, split at top-level functions/classes (whole semantic units);
      other supported code files become a single whole section (split later at
      blank lines if larger than a child budget).
    - Other formats (txt, rst, tex, html, docx, pptx, xlsx, csv/tsv, ipynb): see
      ``formats.py``; they are converted to Markdown first.
"""

import ast
import logging
import os
import re
import statistics
import textwrap
from collections import Counter
from pathlib import Path

import pymupdf
from markdown_it import MarkdownIt

from chunkflow.chunker.formats import PARSERS, md_table
from chunkflow.common.lang import ocr_language
from chunkflow.common.records import Section

_MD = MarkdownIt("commonmark").enable("table")
log = logging.getLogger(__name__)
_HEADING_MAX_LEN = 80

# Python gets AST top-level splitting; other code is split at blank lines when large.
CODE_SUFFIXES = {
    # compiled / general purpose
    ".py", ".pyi", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".cu",
    ".java", ".kt", ".kts", ".scala", ".groovy", ".cs", ".fs", ".go", ".rs",
    ".swift", ".dart", ".zig", ".nim", ".hs", ".ml", ".ex", ".exs", ".erl",
    ".clj", ".lua", ".pl", ".rb", ".php", ".jl", ".r", ".m",
    ".f", ".for", ".f90", ".f95", ".f03",
    # web
    ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".vue", ".svelte",
    ".css", ".scss", ".sass", ".less",
    # shell / build / data definition
    ".sh", ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmake", ".mk",
    ".sql", ".proto", ".graphql", ".tf",
    # configuration
    ".yaml", ".yml", ".toml", ".ini", ".cfg",
}  # fmt: skip
CODE_FILENAMES = {"Dockerfile", "Containerfile", "Makefile", "Jenkinsfile"}
DOC_SUFFIXES = {".md", ".mdx", ".markdown", ".pdf"} | set(PARSERS)
SUPPORTED_SUFFIXES = DOC_SUFFIXES | CODE_SUFFIXES


def is_supported(path: str | Path) -> bool:
    """True if ``path`` can be parsed by :func:`parse_file`."""
    p = Path(path)
    return p.suffix.lower() in SUPPORTED_SUFFIXES or p.name in CODE_FILENAMES


def parse_file(path: str | Path, source_name: str | None = None) -> list[Section]:
    """Parse a single supported file into sections (see ``SUPPORTED_SUFFIXES``).

    Parameters
    ----------
    path : str | Path
        Path to the input file.
    source_name : str | None
        Value recorded as each section's ``source_file`` metadata. Defaults to
        the passed path (e.g. ``a/b.md``); pass a root-relative name to avoid
        recording an absolute path.

    Returns
    -------
    list[Section]
        Sections in reading order with heading paths and page numbers.

    Raises
    ------
    ValueError
        If the file type is not supported.
    """
    p = Path(path)
    source = source_name if source_name is not None else p.as_posix()
    suffix = p.suffix.lower()
    if suffix in (".md", ".mdx", ".markdown"):
        return _parse_md(p, source, group_sections=True)
    if suffix == ".pdf":
        return _parse_pdf(p, source)
    if suffix in PARSERS:
        return PARSERS[suffix](p, source)
    if suffix in CODE_SUFFIXES or p.name in CODE_FILENAMES:
        return _parse_code(p, source)
    raise ValueError(f"unsupported file type: {p.suffix}")


_FRONT_MATTER = re.compile(r"\A(---|\+\+\+)\s*\n(.*?)\n\1\s*(\n|\Z)", re.DOTALL)
_MDX_ESM = re.compile(r"^\s*(import|export)\s")
_DATA_URI = re.compile(r"\(data:[^)]{64,}\)")
_HTML_TAG = re.compile(r"<[^>]+>")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def _strip_front_matter(text: str) -> tuple[str, str | None]:
    """Remove a leading YAML (``---``) / TOML (``+++``) front matter block.

    Returns the remaining text and the front matter ``title`` if any.
    """
    m = _FRONT_MATTER.match(text)
    if not m:
        return text, None
    title = None
    for line in m.group(2).splitlines():
        key, _, value = line.partition(":" if m.group(1) == "---" else "=")
        if key.strip().lower() == "title" and value.strip():
            title = value.strip().strip("'\"")
            break
    return text[m.end() :], title


def _clean_html(block: str) -> str:
    """Keep only the text of a raw HTML/JSX block (tags and comments dropped)."""
    text = _HTML_TAG.sub(" ", _HTML_COMMENT.sub("", block))
    return "\n".join(" ".join(line.split()) for line in text.splitlines()).strip()


def markdown_sections(
    text: str, source: str, group_sections: bool = True, mdx: bool = False
) -> list[Section]:
    """Split Markdown source into heading-delimited sections, keeping structure.

    Each top-level block (paragraph, list, fenced code, table, block quote, HTML)
    is copied *verbatim* from the source using markdown-it line maps, so tables,
    code fences, ``$$`` math and image references survive intact. Front matter is
    removed (its ``title`` becomes the root heading), base64 data-URI images are
    collapsed, and for MDX the ESM ``import``/``export`` lines are dropped and
    JSX/HTML blocks are reduced to their text.

    Parameters
    ----------
    text : str
        Markdown source.
    source : str
        Value recorded as each section's ``source_file`` metadata.
    group_sections : bool
        True to let the chunker merge small sections into larger parents.
    mdx : bool
        Apply the MDX clean-ups described above.

    Returns
    -------
    list[Section]
        Sections ordered as they appear, heading path reflects nesting level.
    """
    text, title = _strip_front_matter(text)
    lines = text.splitlines()
    tokens = _MD.parse(text)
    sections: list[Section] = []
    stack: list[tuple[int, str]] = [(0, title)] if title else []
    buf: list[str] = []

    def flush() -> None:
        body = "\n\n".join(b for b in buf if b.strip()).strip("\n")
        if body:
            sections.append(
                Section(
                    body,
                    " > ".join(h for _, h in stack),
                    None,
                    source,
                    group_sections=group_sections,
                )
            )
        buf.clear()

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.type == "heading_open":
            flush()
            level = int(tok.tag[1])
            heading = tokens[i + 1].content.strip() if i + 1 < len(tokens) else ""
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
            i += 3
            continue
        if tok.level == 0 and tok.map is not None and tok.nesting >= 0:
            block = "\n".join(lines[tok.map[0] : tok.map[1]]).strip("\n")
            if tok.type == "html_block":
                block = _clean_html(block)
            elif tok.type == "code_block":  # indented code -> fenced (atomic)
                block = "```\n" + textwrap.dedent(block) + "\n```"
            elif (
                mdx
                and tok.type == "paragraph_open"
                and all(
                    _MDX_ESM.match(line) or not line.strip()
                    for line in block.splitlines()
                )
            ) or tok.type == "hr":
                block = ""
            buf.append(_DATA_URI.sub("(data:…)", block))
        i += 1
    flush()
    return sections


def _parse_md(path: Path, source: str, group_sections: bool = False) -> list[Section]:
    """Parse a Markdown/MDX file into sections using the heading structure.

    Parameters
    ----------
    path : Path
        Path to the .md/.mdx file.
    source : str
        Value recorded as each section's ``source_file`` metadata.
    group_sections : bool
        True to mark sections so the chunker merges them into larger parents.

    Returns
    -------
    list[Section]
        Sections ordered as they appear, heading path reflects nesting level.
    """
    return markdown_sections(
        path.read_text(encoding="utf-8", errors="replace"),
        source,
        group_sections=group_sections,
        mdx=path.suffix.lower() == ".mdx",
    )


def _parse_code(path: Path, source: str) -> list[Section]:
    """Parse a source code file into whole top-level semantic units.

    Python files are split at top-level function/class boundaries (line ranges
    from the AST) so a unit is never cut in half. Other supported code files have
    no reliable per-language splitter here, so they become a single whole section.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    if not text.strip():
        return []
    if path.suffix.lower() == ".py":
        units = _split_python_top_level(text)
    else:
        units = [text]
    return [
        Section(unit, "", None, source, is_code=True) for unit in units if unit.strip()
    ]


def _split_python_top_level(text: str) -> list[str]:
    """Split Python source at top-level function/class line ranges.

    Returns a list of whole units: each top-level def/class body plus any leading
    docstring/comments as a separate intro unit. Falls back to the whole file on a
    SyntaxError so parsing never drops a broken file.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [text]
    lines = text.splitlines(keepends=True)
    units: list[str] = []
    prev = 0
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = node.lineno - 1
            if start > prev:
                units.append("".join(lines[prev:start]))
            units.append("".join(lines[start : node.end_lineno]))
            prev = node.end_lineno
    if prev < len(lines):
        units.append("".join(lines[prev:]))
    return [u for u in units if u.strip()]


def _block_lines(b: dict) -> list[str]:
    """Extract non-empty text lines from a PyMuPDF text block.

    Parameters
    ----------
    b : dict
        A PyMuPDF ``dict`` text block containing ``lines`` with ``spans``.

    Returns
    -------
    list[str]
        Joined span text per line, right-stripped.
    """
    lines: list[str] = []
    for l in b["lines"]:
        spans = [s["text"] for s in l["spans"] if s["text"]]
        if spans:
            lines.append("".join(spans).rstrip())
    return lines


def _dehyphenate(lines: list[str]) -> list[str]:
    """Join lines broken by a trailing hyphen (hyphenated word wraps).

    Parameters
    ----------
    lines : list[str]
        Text lines from a PDF block.

    Returns
    -------
    list[str]
        Lines with trailing-hyphen wraps merged into the following line.
    """
    out: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].endswith("-") and i + 1 < len(lines):
            out.append(lines[i][:-1] + lines[i + 1].lstrip())
            i += 2
        else:
            out.append(lines[i])
            i += 1
    return out


def _is_page_number(text: str) -> bool:
    """Heuristic: is this text a PDF page number?

    Parameters
    ----------
    text : str
        Candidate text.

    Returns
    -------
    bool
        True if the text is short and only digits (optionally slash-separated).
    """
    t = text.strip()
    return (
        len(t) <= 8
        and bool(t)
        and all(p.isdigit() for p in t.replace("/", " ").split())
    )


def _parse_pdf(path: Path, source: str) -> list[Section]:
    """Parse a PDF file into sections using font size to detect headings.

    Logic flow: extract text blocks -> drop page numbers and repeated headers ->
    group blocks by detected heading size to rebuild the section/heading structure.

    Parameters
    ----------
    path : Path
        Path to the .pdf file.

    Returns
    -------
    list[Section]
        Sections ordered as they appear, with page numbers.
    """
    doc = pymupdf.open(path)
    try:
        return _parse_pdf_blocks(doc, source)
    finally:
        doc.close()


def _pdf_tables(page: pymupdf.Page) -> list[tuple[pymupdf.Rect, str]]:
    """Detect tables on a page and render them as Markdown pipe tables."""
    try:
        found = page.find_tables()
    except Exception as exc:  # noqa: BLE001 - table detection is best effort
        log.debug("table detection failed on page %s: %s", page.number, exc)
        return []
    out = []
    for tab in found.tables:
        rows = _table_rows(page, tab)
        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
            md = md_table(rows)
            if md:
                out.append((pymupdf.Rect(tab.bbox), md))
    return out


def _table_rows(page: pymupdf.Page, tab) -> list[list[str]]:
    """Read each table cell with ``get_text(clip=cell)``.

    ``Table.extract()`` mis-orders characters in some PyMuPDF versions (2.1
    returns ``"32\n."`` for ``"3.2"``); clipped page text is reliable. Falls back
    to ``extract()`` for cells without a bbox (merged cells).
    """
    extracted = tab.extract()
    rows: list[list[str]] = []
    for i, row in enumerate(tab.rows):
        cells = []
        for j, bbox in enumerate(row.cells):
            if bbox is not None:
                text = page.get_text("text", clip=pymupdf.Rect(bbox))
            else:
                text = (
                    extracted[i][j]
                    if i < len(extracted) and j < len(extracted[i])
                    else ""
                )
            cells.append(" ".join((text or "").split()))
        rows.append(cells)
    return rows


def _inside(bbox, rects: list) -> bool:
    r = pymupdf.Rect(bbox)
    c = pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
    return any(c in t for t in rects)


def _reading_order(items: list[dict], width: float) -> list[dict]:
    """Order page items, handling two-column layouts.

    Items are sorted top to bottom; when the page looks two-column (enough
    blocks entirely in each half), consecutive half-width items are grouped
    into bands and each band is read left column first, then right column.
    Full-width items (titles, wide tables/figures) delimit the bands.
    """
    items = sorted(items, key=lambda it: (round(it["bbox"][1], 1), it["bbox"][0]))
    mid, tol = width / 2, width * 0.03
    left = [it for it in items if it["bbox"][2] <= mid + tol]
    right = [it for it in items if it["bbox"][0] >= mid - tol]
    if len(left) < 3 or len(right) < 3:
        return items
    ordered: list[dict] = []
    band: list[dict] = []

    def flush() -> None:
        ordered.extend(it for it in band if it["bbox"][2] <= mid + tol)
        ordered.extend(it for it in band if it["bbox"][2] > mid + tol)
        band.clear()

    for it in items:
        x0, _, x1, _ = it["bbox"]
        if x1 > mid + tol and x0 < mid - tol:  # full width
            flush()
            ordered.append(it)
        else:
            band.append(it)
    flush()
    return ordered


_CAPTION = re.compile(
    r"^(fig\.?|figure|table|tab\.|tableau|graphique)\s*\d", re.IGNORECASE
)


def _ocr_textpage(page: pymupdf.Page):
    """OCR a page; fall back to English if a language pack is missing."""
    language = ocr_language()
    try:
        return page.get_textpage_ocr(full=True, language=language)
    except Exception:
        if language == "eng":
            raise
        log.warning("OCR language '%s' unavailable, falling back to 'eng'", language)
        return page.get_textpage_ocr(full=True, language="eng")


def _page_items(page: pymupdf.Page, ocr: bool) -> tuple[list[dict], bool]:
    """Extract ordered text/table/figure items of a page.

    Returns the items and whether the page looks scanned (images, no text).
    """
    textpage = None
    data = page.get_text("dict")
    text_blocks = [b for b in data["blocks"] if b["type"] == 0 and b.get("lines")]
    image_blocks = [b for b in data["blocks"] if b["type"] == 1]
    area = abs(page.rect) or 1.0
    img_area = sum(abs(pymupdf.Rect(b["bbox"])) for b in image_blocks)
    scanned = not text_blocks and img_area > 0.3 * area
    if scanned and ocr:
        try:
            textpage = _ocr_textpage(page)
            data = page.get_text("dict", textpage=textpage)
            text_blocks = [
                b for b in data["blocks"] if b["type"] == 0 and b.get("lines")
            ]
            image_blocks = []
            scanned = False
        except Exception as exc:  # noqa: BLE001 - Tesseract missing, etc.
            log.warning("OCR failed on page %s: %s", page.number + 1, exc)
    tables = [] if textpage is not None else _pdf_tables(page)
    rects = [r for r, _ in tables]
    items: list[dict] = []
    for b in text_blocks:
        if rects and _inside(b["bbox"], rects):
            continue
        lines = _dehyphenate(_block_lines(b))
        text = " ".join(lines).strip()
        if text:
            size = max(sp["size"] for ln in b["lines"] for sp in ln["spans"])
            items.append(
                {"kind": "text", "bbox": b["bbox"], "size": size, "text": text}
            )
    for rect, md in tables:
        items.append({"kind": "table", "bbox": tuple(rect), "size": 0.0, "text": md})
    for k, b in enumerate(image_blocks, start=1):
        r = pymupdf.Rect(b["bbox"])
        if r.width < 60 or r.height < 60:  # icons, logos, bullets
            continue
        ref = f"page-{page.number + 1}-image-{k}"
        items.append({"kind": "figure", "bbox": b["bbox"], "size": 0.0, "text": ref})
    return _reading_order(items, page.rect.width), scanned


def _parse_pdf_blocks(doc: pymupdf.Document, source: str) -> list[Section]:
    """Parse an opened PDF document into sections using font size to detect headings.

    Logic flow: per page, detect tables (rendered as Markdown and removed from the
    text flow), keep significant images as figure references (merged with an
    adjacent "Figure N ..." caption), order everything in reading order (two-column
    aware) -> drop page numbers and repeated headers/footers -> font-size heading
    detection -> sections whose body is Markdown (one paragraph per text block).
    Scanned pages (images without text) are OCRed when ``CHUNKFLOW_PDF_OCR=1``
    and Tesseract is installed, otherwise reported in a warning.

    Parameters
    ----------
    doc : pymupdf.Document
        Open PDF document (closed by the caller).
    source : str
        Value recorded as each section's ``source_file`` metadata.

    Returns
    -------
    list[Section]
        Sections ordered as they appear, with page numbers.
    """
    n_pages = doc.page_count
    ocr = os.environ.get("CHUNKFLOW_PDF_OCR", "0").lower() in ("1", "true", "yes")
    raw: list[tuple[int, dict]] = []
    scanned_pages: list[int] = []
    for page in doc:
        items, scanned = _page_items(page, ocr)
        if scanned:
            scanned_pages.append(page.number + 1)
        raw.extend((page.number, it) for it in items)
    if scanned_pages:
        log.warning(
            "%s: %d page(s) look scanned (no text layer): %s. Set CHUNKFLOW_PDF_OCR=1 "
            "(requires Tesseract) to OCR them.",
            source,
            len(scanned_pages),
            ", ".join(map(str, scanned_pages[:20])),
        )
    if not raw:
        return []

    counts = Counter(it["text"] for _, it in raw if it["kind"] == "text")
    repeated = {
        t for t, c in counts.items() if c > max(1, int(n_pages * 0.6)) and len(t) < 80
    }
    items = [
        (page, it)
        for page, it in raw
        if it["kind"] != "text"
        or not (_is_page_number(it["text"]) or it["text"] in repeated)
    ]
    # merge each figure with an adjacent caption
    merged: list[tuple[int, dict]] = []
    skip = set()
    for i, (page, it) in enumerate(items):
        if i in skip:
            continue
        if it["kind"] == "figure":
            caption = ""
            for j in (i + 1, i - 1):
                if 0 <= j < len(items) and j not in skip:
                    pj, other = items[j]
                    if (
                        pj == page
                        and other["kind"] == "text"
                        and _CAPTION.match(other["text"])
                    ):
                        caption = other["text"]
                        skip.add(j)
                        if j == i - 1 and merged and merged[-1][1] is other:
                            merged.pop()
                        break
            alt = caption or f"Figure (page {page + 1})"
            it = {**it, "text": f"![{alt}]({it['text']})"}
        merged.append((page, it))
    sizes = [it["size"] for _, it in merged if it["kind"] == "text"]
    if not merged:
        return []
    median = statistics.median(sizes) if sizes else 0.0

    def is_heading(it: dict) -> bool:
        if it["kind"] != "text":
            return False
        text, size = it["text"], it["size"]
        if size <= median * 1.05 or len(text) > _HEADING_MAX_LEN:
            return False
        return not text.endswith((".", ",", ";"))

    levels = {
        s: i + 1
        for i, s in enumerate(
            sorted({it["size"] for _, it in merged if is_heading(it)}, reverse=True)
        )
    }

    sections: list[Section] = []
    stack: list[tuple[int, str]] = []
    buf: list[str] = []
    page_no: int | None = None

    def flush() -> None:
        text = "\n\n".join(buf).strip()
        if text:
            sections.append(
                Section(text, " > ".join(h for _, h in stack), page_no, source)
            )
        buf.clear()

    for page, it in merged:
        if page_no is None:
            page_no = page
        if is_heading(it):
            flush()
            page_no = page
            level = levels[it["size"]]
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, it["text"]))
        else:
            buf.append(it["text"])
    flush()
    return sections
