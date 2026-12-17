"""Converters for additional document formats.

Every converter turns its input into Markdown (headings, paragraphs, lists,
fenced code, pipe tables, display math, image references) and hands it to the
Markdown sectioner, so all formats share the same structure-aware chunking.
Office formats are read with the standard library (``zipfile`` + XML), so no
extra dependency is required.
"""

import csv
import json
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

from chunkflow.common.records import Section

# ---------------------------------------------------------------- helpers


def md_table(rows: list[list[str]]) -> str:
    """Render rows (first row = header) as a Markdown pipe table."""
    rows = [[_cell(c) for c in r] for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def _cell(value) -> str:
    return " ".join(str(value).split()).replace("|", "\\|")


def _sections(markdown: str, source: str) -> list[Section]:
    from chunkflow.chunker.parse import markdown_sections

    return markdown_sections(markdown, source, group_sections=True)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- plain text


def parse_text(path: Path, source: str) -> list[Section]:
    """Plain text: paragraphs separated by blank lines, no heading structure."""
    text = _read(path).replace("\r\n", "\n").strip()
    return [Section(text, "", None, source, group_sections=True)] if text else []


_RST_ADORN = re.compile(r"^([=\-~^\"'`#*+<>_:.])\1{2,}\s*$")


def rst_to_markdown(text: str) -> str:
    """Convert reStructuredText headings/directives to Markdown equivalents."""
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    levels: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        # overline + title + underline
        if _RST_ADORN.match(line) and i + 2 < len(lines) and lines[i + 2] == line:
            title, char, step = lines[i + 1].strip(), "o" + line[0], 3
        elif (
            line.strip()
            and _RST_ADORN.match(nxt)
            and len(nxt.strip()) >= len(line.strip())
        ):
            title, char, step = line.strip(), nxt[0], 2
        else:
            title = None
        if title is not None:
            if char not in levels:
                levels.append(char)
            out += ["", "#" * min(levels.index(char) + 1, 6) + " " + title, ""]
            i += step
            continue
        m = re.match(r"^\.\.\s+(image|figure)::\s*(\S+)", line)
        if m:
            out.append(f"![{m.group(1)}]({m.group(2)})")
        elif re.match(r"^\.\.\s+(code-block|code|sourcecode)::", line):
            out.append("")  # the indented body becomes a Markdown code block
        elif re.match(r"^\.\.\s+math::", line):
            out.append("")
        elif re.match(r"^\.\.\s+\S", line) and not line.strip().endswith("::"):
            out.append("")  # comments / unknown one-line directives
        else:
            out.append(line[:-2] + ":" if line.rstrip().endswith("::") else line)
        i += 1
    return "\n".join(out)


def parse_rst(path: Path, source: str) -> list[Section]:
    """reStructuredText (Sphinx docs)."""
    return _sections(rst_to_markdown(_read(path)), source)


# ---------------------------------------------------------------- LaTeX

_TEX_HEADINGS = {
    "part": 1,
    "chapter": 1,
    "section": 2,
    "subsection": 3,
    "subsubsection": 4,
    "paragraph": 5,
    "subparagraph": 6,
}
_TEX_DROP_ENVS = ("thebibliography", "tikzpicture", "comment")
_TEX_INLINE = re.compile(
    r"\\(?:textbf|textit|emph|texttt|underline|textsc|mbox)\{([^{}]*)\}"
)
_TEX_NOISE = re.compile(
    r"\\(?:label|index|vspace|hspace|newpage|clearpage|maketitle|tableofcontents|"
    r"centering|small|footnotesize|noindent|bigskip|medskip)\*?(?:\{[^{}]*\})?"
)


def _tex_braced(text: str, start: int) -> tuple[str, int]:
    """Return the content of the balanced ``{...}`` starting at ``start``."""
    depth, i = 0, start
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : i], i + 1
        i += 1
    return text[start + 1 :], len(text)


def _tabular_to_md(body: str) -> str:
    body = re.sub(r"\\(hline|toprule|midrule|bottomrule|cline\{[^}]*\})", "", body)
    rows = [r for r in re.split(r"\\\\(?:\[[^\]]*\])?", body) if r.strip()]
    cells = [[c.strip() for c in re.split(r"(?<!\\)&", r)] for r in rows]
    return md_table(cells)


def tex_to_markdown(text: str) -> str:
    """Convert LaTeX source to Markdown while keeping math as LaTeX.

    Sectioning commands become headings, ``tabular`` becomes a pipe table,
    figures are reduced to an image reference plus their caption, lists become
    Markdown lists, display math environments are kept verbatim (atomic blocks
    for the chunker; embedding models handle LaTeX tokens reasonably and BM25
    matches symbol names exactly). Comments, preamble and bibliography are
    removed.
    """
    text = re.sub(r"(?<!\\)%.*", "", text)
    m = re.search(r"\\begin\{document\}(.*?)(\\end\{document\}|\Z)", text, re.DOTALL)
    preamble = text[: m.start()] if m else ""
    body = m.group(1) if m else text
    title = ""
    if (t := re.search(r"\\title\{", preamble + body)) is not None:
        src = preamble + body
        title, _ = _tex_braced(src, t.end() - 1)
    for env in _TEX_DROP_ENVS:
        body = re.sub(
            rf"\\begin\{{{env}\}}.*?\\end\{{{env}\}}", "", body, flags=re.DOTALL
        )

    def figure(mf: re.Match) -> str:
        inner = mf.group(2)
        imgs = re.findall(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]*)\}", inner)
        cap = ""
        if (c := re.search(r"\\caption(?:\[[^\]]*\])?\{", inner)) is not None:
            cap, _ = _tex_braced(inner, c.end() - 1)
        tab = re.search(
            r"\\begin\{tabular\*?\}(?:\{[^}]*\})+(.*?)\\end\{tabular", inner, re.DOTALL
        )
        parts = [f"![{cap or 'figure'}]({p})" for p in imgs]
        if tab:
            parts.append(_tabular_to_md(tab.group(1)))
        label = "Table" if mf.group(1).startswith("table") else "Figure"
        if cap:
            parts.append(f"{label}: {cap}")
        return "\n\n" + "\n\n".join(parts) + "\n\n"

    body = re.sub(
        r"\\begin\{(figure\*?|table\*?|wrapfigure)\}(.*?)\\end\{\1\}",
        figure,
        body,
        flags=re.DOTALL,
    )
    body = re.sub(
        r"\\begin\{tabular\*?\}(?:\{[^}]*\})+(.*?)\\end\{tabular\*?\}",
        lambda mt: "\n\n" + _tabular_to_md(mt.group(1)) + "\n\n",
        body,
        flags=re.DOTALL,
    )
    body = re.sub(
        r"\\begin\{abstract\}(.*?)\\end\{abstract\}",
        r"\n\n## Abstract\n\n\1\n\n",
        body,
        flags=re.DOTALL,
    )
    body = re.sub(
        r"\\begin\{(itemize|enumerate|description)\}|\\end\{(itemize|enumerate|description)\}",
        "\n",
        body,
    )
    body = re.sub(
        r"^\s*\\item(?:\[([^\]]*)\])?\s*",
        lambda mi: f"- {mi.group(1) + ': ' if mi.group(1) else ''}",
        body,
        flags=re.MULTILINE,
    )

    out: list[str] = []
    pos = 0
    pattern = re.compile(r"\\(" + "|".join(_TEX_HEADINGS) + r")\*?(?:\[[^\]]*\])?\{")
    for mh in pattern.finditer(body):
        if mh.start() < pos:
            continue
        heading, end = _tex_braced(body, mh.end() - 1)
        out.append(body[pos : mh.start()])
        out.append(
            f"\n\n{'#' * _TEX_HEADINGS[mh.group(1)]} {' '.join(heading.split())}\n\n"
        )
        pos = end
    out.append(body[pos:])
    md = "".join(out)
    # display math on its own lines so the chunker keeps it atomic
    md = re.sub(
        r"\\\[(.*?)\\\]",
        lambda mm: f"\n\n$$\n{mm.group(1).strip()}\n$$\n\n",
        md,
        flags=re.DOTALL,
    )
    md = re.sub(
        r"(?<!\n)\n?(\\begin\{(equation|align|gather|multline|eqnarray)\*?\})",
        r"\n\n\1",
        md,
    )
    md = re.sub(
        r"(\\end\{(equation|align|gather|multline|eqnarray)\*?\})\n?", r"\1\n\n", md
    )
    md = re.sub(r"[ \t]*\\label\{[^{}]*\}[ \t]*\n?", "", md)
    for _ in range(3):
        md = _TEX_INLINE.sub(r"\1", md)
    md = _TEX_NOISE.sub("", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    if title:
        md = f"---\ntitle: {' '.join(title.split())}\n---\n" + md
    return md


def parse_tex(path: Path, source: str) -> list[Section]:
    """LaTeX source (articles, theses, notes)."""
    return _sections(tex_to_markdown(_read(path)), source)


# ---------------------------------------------------------------- HTML


class _HTMLToMarkdown(HTMLParser):
    SKIP = frozenset(
        {"script", "style", "noscript", "svg", "nav", "footer", "head", "template"}
    )
    BLOCK = frozenset(
        {"p", "div", "section", "article", "main", "blockquote", "header"}
        | {"figure", "figcaption", "dd", "dt"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.pre = 0
        self.table: list[list[str]] | None = None
        self.cell: list[str] | None = None
        self.list_depth = 0

    def _emit(self, s: str) -> None:
        if self.cell is not None:
            self.cell.append(s)
        else:
            self.out.append(s)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self.skip += 1
        if self.skip:
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._emit("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in self.BLOCK:
            self._emit("\n\n")
        elif tag == "br":
            self._emit("\n")
        elif tag in {"ul", "ol"}:
            self.list_depth += 1
            self._emit("\n")
        elif tag == "li":
            self._emit("\n" + "  " * (self.list_depth - 1) + "- ")
        elif tag == "pre":
            self.pre += 1
            self._emit("\n\n```\n")
        elif tag == "code" and not self.pre:
            self._emit("`")
        elif tag == "img":
            self._emit(f"![{a.get('alt') or 'image'}]({a.get('src', '')})")
        elif tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.table.append([])
        elif tag in {"td", "th"} and self.table is not None:
            self.cell = []
        elif tag == "math":
            self._emit(" $" + (a.get("alttext") or "") + "$ ")
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP or tag == "math":
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} or tag in self.BLOCK:
            self._emit("\n\n")
        elif tag in {"ul", "ol"}:
            self.list_depth = max(0, self.list_depth - 1)
            self._emit("\n\n")
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
            self._emit("\n```\n\n")
        elif tag == "code" and not self.pre:
            self._emit("`")
        elif tag in {"td", "th"} and self.cell is not None and self.table:
            self.table[-1].append("".join(self.cell))
            self.cell = None
        elif tag == "table" and self.table is not None:
            rows, self.table = self.table, None
            self.out.append("\n\n" + md_table(rows) + "\n\n")

    def handle_data(self, data):
        if self.skip:
            return
        self._emit(data if self.pre else re.sub(r"\s+", " ", data))


def html_to_markdown(html: str) -> str:
    """Convert HTML to Markdown (headings, lists, code, tables, images)."""
    p = _HTMLToMarkdown()
    p.feed(html)
    p.close()
    md = "".join(p.out)
    md = "\n".join(line.rstrip() for line in md.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def parse_html(path: Path, source: str) -> list[Section]:
    """HTML pages (exported docs, wikis, saved web pages)."""
    return _sections(html_to_markdown(_read(path)), source)


# ---------------------------------------------------------------- Office (OOXML)

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _docx_par_text(p: ET.Element) -> str:
    parts: list[str] = []
    for el in p.iter():
        if el.tag == f"{_W}t" and el.text:
            parts.append(el.text)
        elif el.tag == f"{_W}tab":
            parts.append("\t")
        elif el.tag in (f"{_W}br", f"{_W}cr"):
            parts.append("\n")
        elif el.tag == f"{_WP}docPr":
            alt = el.get("descr") or el.get("title") or el.get("name") or "image"
            parts.append(f" ![{alt}](embedded) ")
        elif el.tag == f"{_M}oMath":
            math = "".join(t.text or "" for t in el.iter(f"{_M}t"))
            parts.append(f" ${math}$ ")
    return "".join(parts).strip()


def docx_to_markdown(path: Path) -> str:
    """Convert a .docx to Markdown: heading styles, lists, tables, images, math."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(f"{_W}body")
    out: list[str] = []
    title = ""
    for el in list(body) if body is not None else []:
        if el.tag == f"{_W}p":
            # skip math runs counted twice (docPr/oMath are handled in text)
            text = _docx_par_text(el)
            if not text:
                continue
            style = el.find(f"{_W}pPr/{_W}pStyle")
            sval = (style.get(f"{_W}val") or "") if style is not None else ""
            m = re.match(r"(?i)heading\s*(\d)", sval)
            if sval.lower() == "title":
                if not title:
                    title = " ".join(text.split())
                else:
                    out.append(text)
            elif m:
                out.append("#" * min(int(m.group(1)), 6) + " " + text)
            elif el.find(f"{_W}pPr/{_W}numPr") is not None or "list" in sval.lower():
                out.append(f"- {text}")
            else:
                out.append(text)
        elif el.tag == f"{_W}tbl":
            rows = [
                [
                    " ".join(_docx_par_text(p) for p in tc.iter(f"{_W}p"))
                    for tc in tr.iter(f"{_W}tc")
                ]
                for tr in el.iter(f"{_W}tr")
            ]
            out.append(md_table(rows))
    # consecutive list items must stay one block
    md = "\n\n".join(out)
    md = re.sub(r"(?m)^(- .*)\n\n(?=- )", r"\1\n", md)
    return f"---\ntitle: {title}\n---\n{md}" if title else md


def parse_docx(path: Path, source: str) -> list[Section]:
    """Word documents (.docx)."""
    return _sections(docx_to_markdown(path), source)


def _num(name: str) -> int:
    m = re.search(r"(\d+)", Path(name).stem)
    return int(m.group(1)) if m else 0


def _pptx_shape_text(sp: ET.Element) -> str:
    paras = []
    for p in sp.iter(f"{_A}p"):
        t = "".join(r.text or "" for r in p.iter(f"{_A}t")).strip()
        if t:
            paras.append(t)
    return "\n".join(paras)


def parse_pptx(path: Path, source: str) -> list[Section]:
    """PowerPoint decks (.pptx): one section per slide (+ speaker notes)."""
    sections: list[Section] = []
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        slides = sorted(
            (n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=_num
        )
        for name in slides:
            n = _num(name)
            root = ET.fromstring(z.read(name))
            title, parts = "", []
            for sp in root.iter(f"{_P}sp"):
                ph = sp.find(f".//{_P}nvPr/{_P}ph")
                text = _pptx_shape_text(sp)
                if not text:
                    continue
                if (
                    ph is not None
                    and ph.get("type") in ("title", "ctrTitle")
                    and not title
                ):
                    title = " ".join(text.split())
                else:
                    lines = text.split("\n")
                    parts.append(
                        "\n".join(f"- {line}" for line in lines)
                        if len(lines) > 1
                        else text
                    )
            for tbl in root.iter(f"{_A}tbl"):
                rows = [
                    [_pptx_shape_text(tc) for tc in tr.iter(f"{_A}tc")]
                    for tr in tbl.iter(f"{_A}tr")
                ]
                parts.append(md_table(rows))
            for pic in root.iter(f"{_P}pic"):
                pr = pic.find(f".//{_P}cNvPr")
                if pr is not None and (pr.get("descr") or pr.get("title")):
                    parts.append(f"![{pr.get('descr') or pr.get('title')}](embedded)")
            notes = f"ppt/notesSlides/notesSlide{n}.xml"
            if notes in names:
                nroot = ET.fromstring(z.read(notes))
                ntext = "\n".join(
                    _pptx_shape_text(sp)
                    for sp in nroot.iter(f"{_P}sp")
                    if (ph := sp.find(f".//{_P}nvPr/{_P}ph")) is not None
                    and ph.get("type") == "body"
                ).strip()
                if ntext:
                    parts.append(f"Speaker notes: {ntext}")
            body = "\n\n".join(p for p in parts if p.strip())
            if body or title:
                heading = f"Slide {n}" + (f": {title}" if title else "")
                sections.append(
                    Section(body or title, heading, n, source, group_sections=True)
                )
    return sections


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref or "A")
    idx = 0
    for ch in letters.group(0) if letters else "A":
        idx = idx * 26 + ord(ch) - 64
    return idx - 1


def parse_xlsx(path: Path, source: str) -> list[Section]:
    """Excel workbooks (.xlsx): one section per sheet, rendered as a table."""
    sections: list[Section] = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = [
                "".join(t.text or "" for t in si.iter(f"{_S}t"))
                for si in sroot.iter(f"{_S}si")
            ]
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for rel in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
                rels[rel.get("Id")] = "xl/" + rel.get("Target", "").lstrip(
                    "/"
                ).removeprefix("xl/")
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        for i, sheet in enumerate(wb.iter(f"{_S}sheet"), start=1):
            target = rels.get(sheet.get(f"{_R}id"), f"xl/worksheets/sheet{i}.xml")
            if target not in names:
                continue
            rows: list[list[str]] = []
            for row in ET.fromstring(z.read(target)).iter(f"{_S}row"):
                cells: dict[int, str] = {}
                for c in row.iter(f"{_S}c"):
                    v = c.find(f"{_S}v")
                    if c.get("t") == "s" and v is not None and v.text:
                        val = shared[int(v.text)]
                    elif c.get("t") == "inlineStr":
                        val = "".join(t.text or "" for t in c.iter(f"{_S}t"))
                    else:
                        val = v.text if v is not None and v.text else ""
                    cells[_col_index(c.get("r", ""))] = val
                if cells:
                    rows.append([cells.get(j, "") for j in range(max(cells) + 1)])
            table = md_table(rows)
            if table:
                name = sheet.get("name") or f"Sheet {i}"
                sections.append(
                    Section(table, f"Sheet: {name}", None, source, group_sections=True)
                )
    return sections


# ---------------------------------------------------------------- tabular / notebooks


def parse_csv(path: Path, source: str) -> list[Section]:
    """CSV/TSV files rendered as one Markdown table (split by rows when large)."""
    text = _read(path)
    delimiter = "\t" if path.suffix.lower() == ".tsv" else None
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    rows = list(csv.reader(text.splitlines(), delimiter=delimiter))
    table = md_table(rows)
    return [Section(table, "", None, source, group_sections=True)] if table else []


def notebook_to_markdown(nb: dict, max_output_lines: int = 20) -> str:
    """Convert a Jupyter notebook to Markdown (markdown, code, short outputs)."""
    lang = nb.get("metadata", {}).get("language_info", {}).get("name", "python")
    out: list[str] = []
    for cell in nb.get("cells", []):
        src = "".join(cell.get("source", []))
        if not src.strip():
            continue
        if cell.get("cell_type") == "markdown":
            out.append(src)
        elif cell.get("cell_type") == "code":
            out.append(f"```{lang}\n{src.rstrip()}\n```")
            texts = []
            for o in cell.get("outputs", []):
                data = o.get("text") or o.get("data", {}).get("text/plain") or []
                texts.append("".join(data))
            output = "\n".join(t for t in texts if t.strip()).rstrip()
            if output:
                lines = output.split("\n")
                if len(lines) > max_output_lines:
                    lines = lines[:max_output_lines] + ["…"]
                out.append("```text\n" + "\n".join(lines) + "\n```")
    return "\n\n".join(out)


def parse_ipynb(path: Path, source: str) -> list[Section]:
    """Jupyter notebooks (.ipynb)."""
    return _sections(notebook_to_markdown(json.loads(_read(path))), source)


PARSERS = {
    ".txt": parse_text,
    ".text": parse_text,
    ".rst": parse_rst,
    ".tex": parse_tex,
    ".html": parse_html,
    ".htm": parse_html,
    ".xhtml": parse_html,
    ".docx": parse_docx,
    ".pptx": parse_pptx,
    ".xlsx": parse_xlsx,
    ".csv": parse_csv,
    ".tsv": parse_csv,
    ".ipynb": parse_ipynb,
}
