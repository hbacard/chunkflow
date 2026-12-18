"""End-to-end CLI: run + search on Qdrant embedded mode with a fake embedder."""

import json
import re

import httpx
import pytest

from chunkflow import cli
from chunkflow.chunker.__main__ import find_files
from tests.test_retrieval_local import _FakeBM25


def _fake_embed_client():
    vocab = ["install", "pip", "qdrant", "table", "energy", "calibration", "docker"]

    def handler(request):
        texts = json.loads(request.content)["input"]
        data = []
        for t in texts:
            words = re.findall(r"\w+", t.lower())
            vec = [float(words.count(w)) + 0.01 for w in vocab]
            data.append({"embedding": vec})
        return httpx.Response(200, json={"data": data})

    return httpx.Client(base_url="http://t", transport=httpx.MockTransport(handler))


@pytest.fixture
def env(monkeypatch, tmp_path):
    from chunkflow.ingester import ingest, retrieve

    fake = _FakeBM25()
    monkeypatch.setattr(ingest, "_sparse_embedder", lambda: fake)
    monkeypatch.setattr(retrieve, "_sparse_embedder", lambda: fake)
    monkeypatch.setattr(
        "chunkflow.embedder.embed.make_client", lambda: _fake_embed_client()
    )
    docs = tmp_path / "docs"
    (docs / "sub").mkdir(parents=True)
    (docs / ".git").mkdir()
    (docs / ".git" / "x.md").write_text("# ignored", encoding="utf-8")
    (docs / "install.md").write_text(
        "# Install\n\nUse pip install chunkflow then start qdrant with docker.\n",
        encoding="utf-8",
    )
    (docs / "sub" / "calib.csv").write_text(
        "energy,calibration\n10,3.2\n", encoding="utf-8"
    )
    return docs, str(tmp_path / "qdrant_local")


def test_find_files_skips_hidden_dirs(env):
    docs, _ = env
    assert [p.name for p in find_files(docs)] == ["install.md", "calib.csv"]


def test_run_then_search(env, capsys):
    docs, db = env
    cli.main(["-q", "run", "--input", str(docs), "--url", db, "--collection", "t"])
    cli.main(["search", "pip install", "--url", db, "--collection", "t", "--json"])
    results = json.loads(capsys.readouterr().out)
    assert results[0]["source_file"] == "install.md"
    assert "pip install" in results[0]["matched_text"]

    cli.main(["search", "energy calibration", "--url", db, "--collection", "t"])
    out = capsys.readouterr().out
    assert out.startswith("[1] sub/calib.csv")


def test_rerun_replaces_stale_chunks(env, capsys):
    docs, db = env
    args = ["-q", "run", "--input", str(docs), "--url", db, "--collection", "t"]
    cli.main(args)
    (docs / "install.md").write_text("# Install\n\nNew text only.\n", encoding="utf-8")
    cli.main(args)
    cli.main(["search", "pip install", "--url", db, "--collection", "t", "--json"])
    results = json.loads(capsys.readouterr().out)
    assert all("pip install" not in r["text"] for r in results)


def test_bad_file_is_skipped(env, caplog):
    docs, _ = env
    (docs / "broken.docx").write_bytes(b"not a zip")
    from chunkflow.chunker.__main__ import chunk_path

    records = chunk_path(str(docs))
    assert "skipped broken.docx" in caplog.text
    assert any(r["source_file"] == "install.md" for r in records)


def test_formats_command(capsys):
    cli.main(["formats"])
    out = capsys.readouterr().out
    assert ".docx" in out and ".tex" in out and ".py" in out
