"""PDF layout handling: tables, figures + captions, two columns, scanned pages."""

import logging

import pymupdf

from chunkflow.chunker.parse import parse_file


def _grid_table(page, x0, y0, rows, col_w=120, row_h=22):
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            r = pymupdf.Rect(
                x0 + j * col_w,
                y0 + i * row_h,
                x0 + (j + 1) * col_w,
                y0 + (i + 1) * row_h,
            )
            page.draw_rect(r, color=(0, 0, 0), width=0.8)
            page.insert_text((r.x0 + 4, r.y1 - 6), cell, fontsize=10)


def _png(path):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 120), False)
    pix.set_rect(pix.irect, (200, 30, 30))
    pix.save(path)
    return path


def test_pdf_table_and_figure_caption(tmp_path):
    p = tmp_path / "rep.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 60), "Results", fontsize=22)
    page.insert_text((72, 100), "The measured resolution is below.", fontsize=11)
    _grid_table(page, 72, 120, [["Energy", "Resolution"], ["10", "3.2"], ["50", "1.5"]])
    page.insert_image(
        pymupdf.Rect(72, 220, 272, 340), filename=str(_png(tmp_path / "i.png"))
    )
    page.insert_text((72, 360), "Figure 1: Resolution versus energy", fontsize=11)
    doc.save(p)
    doc.close()

    (sec,) = parse_file(p)
    assert sec.heading_path == "Results"
    assert "| Energy | Resolution |" in sec.text and "| 50 | 1.5 |" in sec.text
    # table cells are not duplicated as loose text
    assert sec.text.count("3.2") == 1
    assert "![Figure 1: Resolution versus energy](page-1-image-1)" in sec.text


def test_two_column_reading_order(tmp_path):
    p = tmp_path / "cols.pdf"
    doc = pymupdf.open()
    page = doc.new_page()  # 595 wide
    page.insert_text(
        (60, 50), "Wide Title Spanning The Whole Page Width Here", fontsize=11
    )
    for i in range(4):
        page.insert_text((60, 100 + 60 * i), f"Left paragraph {i}.", fontsize=11)
    for i in range(4):
        page.insert_text((330, 100 + 60 * i), f"Right paragraph {i}.", fontsize=11)
    doc.save(p)
    doc.close()
    text = " ".join(s.text for s in parse_file(p))
    order = [text.index(f"Left paragraph {i}") for i in range(4)] + [
        text.index(f"Right paragraph {i}") for i in range(4)
    ]
    assert order == sorted(order), "left column must be read before right column"


def test_scanned_page_is_reported(tmp_path, caplog):
    p = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, filename=str(_png(tmp_path / "s.png")))
    doc.save(p)
    doc.close()
    with caplog.at_level(logging.WARNING):
        sections = parse_file(p)
    assert "look scanned" in caplog.text
    assert all("page-1-image" in s.text for s in sections)
