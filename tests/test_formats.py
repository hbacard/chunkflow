"""Additional document formats, converted to Markdown before chunking."""

import json
import zipfile

import pytest

from chunkflow.chunker.chunk import chunk_sections
from chunkflow.chunker.parse import is_supported, parse_file

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


def _w_par(text, style=None):
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


def _w_tbl(rows):
    trs = "".join(
        "<w:tr>" + "".join(f"<w:tc>{_w_par(c)}</w:tc>" for c in r) + "</w:tr>"
        for r in rows
    )
    return f"<w:tbl>{trs}</w:tbl>"


def test_docx_headings_tables(tmp_path):
    body = (
        _w_par("My Report", "Title")
        + _w_par("Results", "Heading1")
        + _w_par("Efficiency improved.")
        + _w_tbl([["Run", "Eff"], ["1", "0.91"]])
    )
    p = _zip(
        tmp_path / "r.docx",
        {"word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>"},
    )
    (sec,) = parse_file(p)
    assert sec.heading_path == "My Report > Results"
    assert "| Run | Eff |" in sec.text and "| 1 | 0.91 |" in sec.text


def test_pptx_slides_and_notes(tmp_path):
    ns = (
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    )

    def sp(text, ph=None):
        php = f'<p:nvSpPr><p:nvPr><p:ph type="{ph}"/></p:nvPr></p:nvSpPr>' if ph else ""
        return f"<p:sp>{php}<p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>"

    slide = f"<p:sld {ns}><p:cSld><p:spTree>{sp('Overview', 'title')}{sp('Point A')}</p:spTree></p:cSld></p:sld>"
    notes = f"<p:notes {ns}><p:cSld><p:spTree>{sp('Say hello', 'body')}</p:spTree></p:cSld></p:notes>"
    p = _zip(
        tmp_path / "s.pptx",
        {"ppt/slides/slide1.xml": slide, "ppt/notesSlides/notesSlide1.xml": notes},
    )
    (sec,) = parse_file(p)
    assert sec.heading_path == "Slide 1: Overview" and sec.page_number == 1
    assert "Point A" in sec.text and "Speaker notes: Say hello" in sec.text


def test_xlsx_sheet_as_table(tmp_path):
    s = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    p = _zip(
        tmp_path / "b.xlsx",
        {
            "xl/workbook.xml": f'<workbook {s}><sheets><sheet name="Data"/></sheets></workbook>',
            "xl/sharedStrings.xml": f"<sst {s}><si><t>name</t></si><si><t>x</t></si></sst>",
            "xl/worksheets/sheet1.xml": f'<worksheet {s}><sheetData><row><c r="A1" t="s"><v>0</v></c>'
            '<c r="B1" t="inlineStr"><is><t>value</t></is></c></row>'
            '<row><c r="A2" t="s"><v>1</v></c><c r="B2"><v>2.5</v></c></row>'
            "</sheetData></worksheet>",
        },
    )
    (sec,) = parse_file(p)
    assert sec.heading_path == "Sheet: Data"
    assert "| name | value |" in sec.text and "| x | 2.5 |" in sec.text


def test_latex_sections_math_tables_figures(tmp_path):
    p = tmp_path / "n.tex"
    p.write_text(
        r"""\documentclass{article}
\title{Notes}
\begin{document}
\section{Theory} % a comment
Probability is \emph{small}:
\begin{equation}
P = \sin^2(2\theta)
\label{eq:p}
\end{equation}
\subsection*{Data}
\begin{table}\begin{tabular}{lc}\hline Run & N \\ A & 12 \\ \end{tabular}
\caption{Counts}\end{table}
\begin{figure}\includegraphics[width=3cm]{osc.pdf}\caption{Osc plot}\end{figure}
\end{document}""",
        encoding="utf-8",
    )
    secs = parse_file(p)
    assert [s.heading_path for s in secs] == ["Notes > Theory", "Notes > Theory > Data"]
    assert "a comment" not in secs[0].text and "\\label" not in secs[0].text
    assert "\\begin{equation}\nP = \\sin^2(2\\theta)\n\\end{equation}" in secs[0].text
    assert "| Run | N |" in secs[1].text and "Table: Counts" in secs[1].text
    assert "![Osc plot](osc.pdf)" in secs[1].text


def test_html_to_sections(tmp_path):
    p = tmp_path / "p.html"
    p.write_text(
        "<html><head><script>x=1</script></head><body><nav>menu</nav><h1>Guide</h1>"
        "<p>Hello <b>world</b>.</p><h2>T</h2><table><tr><th>a</th><th>b</th></tr>"
        "<tr><td>1</td><td>2</td></tr></table><pre>def f():\n    return 1</pre>"
        '<img src="x.png" alt="diagram"></body></html>',
        encoding="utf-8",
    )
    secs = parse_file(p)
    text = "\n".join(s.text for s in secs)
    assert [s.heading_path for s in secs] == ["Guide", "Guide > T"]
    assert "menu" not in text and "x=1" not in text
    assert "| 1 | 2 |" in text and "```\ndef f():\n    return 1\n```" in text
    assert "![diagram](x.png)" in text


def test_rst_headings_and_code(tmp_path):
    p = tmp_path / "d.rst"
    p.write_text(
        "Title\n=====\n\nIntro.\n\nSub\n---\n\n.. code-block:: python\n\n    print(1)\n",
        encoding="utf-8",
    )
    secs = parse_file(p)
    assert [s.heading_path for s in secs] == ["Title", "Title > Sub"]
    assert "```\nprint(1)\n```" in secs[1].text


def test_csv_and_tsv(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("a;b\n1;2\n", encoding="utf-8")
    (sec,) = parse_file(p)
    assert sec.text == "| a | b |\n|---|---|\n| 1 | 2 |"
    q = tmp_path / "t.tsv"
    q.write_text("x\ty|z\n", encoding="utf-8")
    assert "y\\|z" in parse_file(q)[0].text


def test_ipynb_cells(tmp_path):
    nb = {
        "metadata": {"language_info": {"name": "python"}},
        "cells": [
            {"cell_type": "markdown", "source": ["# Analysis\n", "Intro."]},
            {
                "cell_type": "code",
                "source": ["print(42)"],
                "outputs": [{"output_type": "stream", "text": ["42\n"]}],
            },
        ],
    }
    p = tmp_path / "a.ipynb"
    p.write_text(json.dumps(nb), encoding="utf-8")
    (sec,) = parse_file(p)
    assert sec.heading_path == "Analysis"
    assert "```python\nprint(42)\n```" in sec.text and "```text\n42\n```" in sec.text


def test_txt_and_code_filenames(tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text("Para one.\n\nPara two.", encoding="utf-8")
    records = chunk_sections(parse_file(p))
    assert records[0]["text"] == "Para one.\n\nPara two."
    d = tmp_path / "Dockerfile"
    d.write_text("FROM python:3.12\n", encoding="utf-8")
    assert is_supported(d) and parse_file(d)[0].is_code


@pytest.mark.parametrize("name", ["a.doc", "a.odt", "a.epub", "a.png", "a.json"])
def test_unsupported(name):
    assert not is_supported(name)
