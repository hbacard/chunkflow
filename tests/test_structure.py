"""Structure-aware parsing/chunking: tables, code, math, front matter, MDX."""

from chunkflow.chunker.blocks import block_kind, split_blocks
from chunkflow.chunker.chunk import chunk_sections, split_children
from chunkflow.chunker.parse import markdown_sections, parse_file
from chunkflow.common.tokens import count_tokens

TABLE = "| name | value |\n|------|-------|\n" + "\n".join(
    f"| key{i} | some longer value number {i} |" for i in range(200)
)

CODE = (
    "```python\n"
    + "\n\n".join(f"def f{i}(x):\n    return x * {i}  # compute" for i in range(150))
    + "\n```"
)


def test_md_keeps_tables_code_math_and_images():
    md = (
        "---\ntitle: My Guide\n---\n# Intro\n\nSee ![arch](img/a.png).\n\n"
        "| a | b |\n|---|---|\n| 1 | 2 |\n\n```bash\npip install x\n\nrun\n```\n\n"
        "$$\nE = mc^2\n$$\n"
    )
    (sec,) = markdown_sections(md, "g.md")
    assert sec.heading_path == "My Guide > Intro"
    assert "| 1 | 2 |" in sec.text
    assert "```bash\npip install x\n\nrun\n```" in sec.text
    assert "E = mc^2" in sec.text and "![arch](img/a.png)" in sec.text
    kinds = [block_kind(b) for b in split_blocks(sec.text)]
    assert kinds == ["prose", "table", "code", "math"]


def test_data_uri_images_are_collapsed():
    md = "# A\n\n![x](data:image/png;base64," + "A" * 500 + ")\n"
    (sec,) = markdown_sections(md, "a.md")
    assert "AAAA" not in sec.text


def test_mdx_drops_esm_and_jsx_tags(tmp_path):
    p = tmp_path / "page.mdx"
    p.write_text(
        "import Tabs from '@theme/Tabs'\n\n# Title\n\n<Tabs>\n<Tab>Hello tab</Tab>\n"
        "</Tabs>\n\nBody text.\n",
        encoding="utf-8",
    )
    text = " ".join(s.text for s in parse_file(p))
    assert "import Tabs" not in text and "<Tab>" not in text
    assert "Hello tab" in text and "Body text." in text


def test_large_table_split_repeats_header():
    chunks = split_children(TABLE, budget=200)
    assert len(chunks) > 1
    for c in chunks:
        assert c.startswith("| name | value |\n|------|-------|")
        assert count_tokens(c) <= 220
    rows = [line for c in chunks for line in c.split("\n")[2:]]
    assert len(rows) == 200


def test_large_code_block_split_keeps_fences_and_functions():
    chunks = split_children(CODE, budget=200)
    assert len(chunks) > 1
    for c in chunks:
        assert c.startswith("```python") and c.rstrip().endswith("```")
        assert c.count("def ") == c.count("return x")  # no def cut from its body


def test_children_carry_their_own_section_heading(tmp_path):
    p = tmp_path / "d.md"
    p.write_text("# A\n\nalpha text.\n\n## B\n\nbeta text.\n", encoding="utf-8")
    records = chunk_sections(parse_file(p))
    parents = [r for r in records if r["chunk_type"] == "parent"]
    children = {r["text"]: r for r in records if r["chunk_type"] == "child"}
    assert len(parents) == 1
    assert "## B" in parents[0]["text"]
    assert children["alpha text."]["heading_path"] == "A"
    assert children["beta text."]["heading_path"] == "A > B"


def test_overlap_between_prose_children():
    text = " ".join(f"Sentence number {i} talks about apples." for i in range(120))
    chunks = split_children(text, budget=100, overlap=30)
    assert len(chunks) > 2
    first_last = chunks[0].split(". ")[-1].rstrip(".")
    assert first_last in chunks[1]


def test_long_python_function_is_split(tmp_path):
    body = "\n".join(f"    x{i} = compute({i})" for i in range(400))
    p = tmp_path / "big.py"
    p.write_text(f"def big():\n{body}\n    return x0\n", encoding="utf-8")
    records = chunk_sections(parse_file(p), child_tokens=300)
    children = [r for r in records if r["chunk_type"] == "child"]
    assert len(children) > 1
    assert all(r["token_count"] <= 300 for r in children)


def test_language_settings(monkeypatch):
    from chunkflow.common import lang

    monkeypatch.setenv("CHUNKFLOW_LANG", "fr")
    monkeypatch.delenv("CHUNKFLOW_BM25_LANG", raising=False)
    monkeypatch.delenv("CHUNKFLOW_OCR_LANG", raising=False)
    assert lang.bm25_language() == "french"
    assert lang.ocr_language() == "fra+eng"
    from chunkflow.chunker.blocks import sentences

    assert sentences("Voici la phrase un. Et voici la deux.") == [
        "Voici la phrase un.",
        "Et voici la deux.",
    ]
    monkeypatch.setenv("CHUNKFLOW_OCR_LANG", "eng")
    assert lang.ocr_language() == "eng"
