from chunkflow.chunker.chunk import CHILD_TOKENS, chunk_sections
from chunkflow.chunker.parse import parse_file


def test_md_section_detection(sample_md):
    sections = parse_file(sample_md)
    assert [s.heading_path for s in sections] == [
        "Doc > Installation",
        "Doc > Advanced",
    ]
    assert "More installation text." in sections[0].text
    assert sections[0].page_number is None


def test_pdf_section_detection(sample_pdf):
    sections = parse_file(sample_pdf)
    assert len(sections) == 1
    assert sections[0].heading_path == "Doc > Installation"
    assert sections[0].page_number == 0
    assert "Body paragraph number 3" in sections[0].text


def test_children_preserve_sentences(sample_md):
    records = chunk_sections(parse_file(sample_md))
    parents = {r["id"]: r for r in records if r["chunk_type"] == "parent"}
    children = [r for r in records if r["chunk_type"] == "child"]
    assert children, "expected children chunks"
    assert all(r["token_count"] <= CHILD_TOKENS for r in children)
    from pysbd import Segmenter

    seg = Segmenter(language="en", clean=False)
    for child in children:
        parent_text = parents[child["parent_id"]]["text"]
        for sentence in seg.segment(child["text"]):
            assert sentence.strip() in parent_text, "child cuts a sentence in half"


def test_parent_linkage(sample_md):
    records = chunk_sections(parse_file(sample_md))
    parents = [r for r in records if r["chunk_type"] == "parent"]
    children = [r for r in records if r["chunk_type"] == "child"]
    by_id = {r["id"]: r for r in parents}
    sections = {s.heading_path: s.text for s in parse_file(sample_md)}
    for child in children:
        parent = by_id[child["parent_id"]]
        # a parent may group several sections: each child keeps the heading of
        # the section it comes from, which must be part of its parent
        assert child["heading_path"] in sections
        assert child["text"].split(". ")[0] in sections[child["heading_path"]]
        assert child["heading_path"].split(" > ")[-1] in parent["text"] or (
            child["heading_path"] == parent["heading_path"]
        )
        assert parent["token_count"] >= child["token_count"]
    assert all(r["parent_id"] is None for r in parents)
    from collections import defaultdict

    per_parent = defaultdict(list)
    for c in children:
        per_parent[c["parent_id"]].append(c["child_index"])
    for indexes in per_parent.values():
        assert indexes == list(range(len(indexes)))


def test_url_mapping():
    from chunkflow.common.records import Section

    sections = [
        Section("alpha text", "A", None, "known.md"),
        Section("beta text", "B", None, "unknown.md"),
    ]
    records = chunk_sections(sections, {"known.md": "https://example.com/known"})
    by_file = {
        r["source_file"]: r["source_url"]
        for r in records
        if r["chunk_type"] == "parent"
    }
    assert by_file["known.md"] == "https://example.com/known"
    assert by_file["unknown.md"] is None


def test_pdf_filters_page_numbers_and_headers(tmp_path):
    import pymupdf

    p = tmp_path / "garbage.pdf"
    doc = pymupdf.open()
    for i in range(4):
        page = doc.new_page()
        page.insert_text((72, 40), "Running Header", fontsize=10)
        page.insert_text((72, 100), f"Body sentence {i}.", fontsize=12)
        page.insert_text((300, 800), "7", fontsize=10)
    doc.save(p)
    doc.close()

    text = " ".join(s.text for s in parse_file(p))
    assert "Running Header" not in text
    assert "7" not in text
    assert "Body sentence 0." in text


def test_mdx_sections_merge_into_larger_parent(tmp_path):
    p = tmp_path / "guide.mdx"
    p.write_text(
        "# A\nparagraph one.\n\n## B\nparagraph two.\n\n## C\nparagraph three.\n",
        encoding="utf-8",
    )
    records = chunk_sections(parse_file(p))
    parents = [r for r in records if r["chunk_type"] == "parent"]
    assert len(parents) == 1, "mdx sections should merge into one parent"
    assert "paragraph one." in parents[0]["text"]
    assert "paragraph three." in parents[0]["text"]


def test_md_sections_merge_into_larger_parent(tmp_path):
    p = tmp_path / "notes.md"
    p.write_text(
        "# A\nparagraph one.\n\n# B\nparagraph two.\n",
        encoding="utf-8",
    )
    records = chunk_sections(parse_file(p))
    parents = [r for r in records if r["chunk_type"] == "parent"]
    assert len(parents) == 1, "md sections should merge into one parent"
    assert "paragraph one." in parents[0]["text"]
    assert "paragraph two." in parents[0]["text"]


def test_python_code_parent_whole_file_children_top_level(tmp_path):
    p = tmp_path / "mod.py"
    p.write_text(
        '"""Module doc."""\n'
        "import os\n\n"
        "def alpha():\n"
        "    return 'a'\n\n"
        "class Beta:\n"
        "    pass\n",
        encoding="utf-8",
    )
    sections = parse_file(p)
    assert all(s.is_code for s in sections)
    # whole top-level units, no def cut in half
    joined = "\n".join(s.text for s in sections)
    assert "def alpha():" in joined and "class Beta:" in joined

    records = chunk_sections(sections)
    parents = [r for r in records if r["chunk_type"] == "parent"]
    children = [r for r in records if r["chunk_type"] == "child"]
    assert len(parents) == 1
    assert (
        parents[0]["text"].startswith('"""Module doc"""')
        or "import os" in parents[0]["text"]
    )
    # at least one child per top-level def
    assert any("class Beta" in c["text"] for c in children)
    assert any("def alpha" in c["text"] for c in children)


def test_nonpython_code_is_whole_chunk(tmp_path):
    p = tmp_path / "main.c"
    p.write_text("#include <stdio.h>\nint main() { return 0; }\n", encoding="utf-8")
    records = chunk_sections(parse_file(p))
    parents = [r for r in records if r["chunk_type"] == "parent"]
    children = [r for r in records if r["chunk_type"] == "child"]
    assert len(parents) == 1
    assert len(children) == 1
    assert children[0]["text"] == parents[0]["text"]


def test_special_token_text_does_not_crash():
    from chunkflow.common.records import Section

    sections = [Section("A doc mentioning <|endoftext|> literally.", "A", 1, "x.md")]
    records = chunk_sections(sections)
    assert any("<|endoftext|>" in r["text"] for r in records)


def test_offline_token_fallback(monkeypatch):
    from chunkflow.common import tokens

    monkeypatch.setattr(tokens, "_encoder", lambda: None)
    assert tokens.count_tokens("hello world, this is a test") > 0
