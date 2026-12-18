import json

import httpx

from chunkflow.embedder.embed import (
    BATCH_SIZE,
    _embed_batch,
    embed_records,
    make_client,
    run,
)


def _mock_client(requests_log=None):
    def handler(request):
        if requests_log is not None:
            requests_log.append(request)
        body = json.loads(request.content)
        n = len(body["input"])
        return httpx.Response(
            200, json={"data": [{"embedding": [0.5] * 8} for _ in range(n)]}
        )

    return httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler))


def _records(n_children=3):
    records = [{"id": "p", "chunk_type": "parent", "text": "x"}]
    for i in range(n_children):
        records.append({"id": f"c{i}", "chunk_type": "child", "text": f"text {i}"})
    return records


def test_embed_batch_shape():
    vectors = _embed_batch(_mock_client(), ["a", "b"])
    assert vectors == [[0.5] * 8, [0.5] * 8]


def test_embed_records_only_children():
    records = _records()
    embed_records(records, _mock_client())
    assert "dense_vector" not in records[0]
    for rec in records[1:]:
        assert rec["dense_vector"] == [0.5] * 8


def test_embed_batches_children():
    log = []
    records = _records(n_children=BATCH_SIZE + 3)
    embed_records(records, _mock_client(log))
    assert len(log) == 2
    assert len(log[0].content and json.loads(log[0].content)["input"]) == BATCH_SIZE


def test_run(monkeypatch, tmp_path):
    monkeypatch.setattr("chunkflow.embedder.embed.make_client", _mock_client)
    inp = tmp_path / "chunks.json"
    inp.write_text(json.dumps(_records()))
    out = tmp_path / "embedded.json"
    run(str(inp), str(out))
    data = json.loads(out.read_text())
    assert data[0] == {"id": "p", "chunk_type": "parent", "text": "x"}
    assert data[1]["dense_vector"] == [0.5] * 8


def test_make_client_sends_bearer_key(monkeypatch):
    monkeypatch.setenv("EMBEDDING_API_KEY", "s3cret")
    client = make_client()
    assert client.headers.get("Authorization") == "Bearer s3cret"


def test_make_client_no_key_no_auth_header(monkeypatch):
    monkeypatch.delenv("EMBEDDING_API_KEY", raising=False)
    assert make_client().headers.get("Authorization") is None


def test_known_model_prompts(monkeypatch):
    from chunkflow.embedder.embed import prompts

    monkeypatch.delenv("EMBEDDING_QUERY_PREFIX", raising=False)
    monkeypatch.delenv("EMBEDDING_DOC_PREFIX", raising=False)
    q, d = prompts("embeddinggemma-2:440m")
    assert q.startswith("task: search result") and "{title}" in d
    assert prompts("nomic-embed-text") == ("search_query: ", "search_document: ")
    assert prompts("some-unknown-model") == ("", "")


def test_prompt_env_override(monkeypatch):
    from chunkflow.embedder.embed import prompts

    monkeypatch.setenv("EMBEDDING_QUERY_PREFIX", "Q: ")
    monkeypatch.setenv("EMBEDDING_DOC_PREFIX", "")
    assert prompts("embeddinggemma") == ("Q: ", "")


def test_document_input_has_context(monkeypatch):
    from chunkflow.embedder.embed import document_input

    monkeypatch.setenv("EMBEDDING_MODEL", "embeddinggemma")
    monkeypatch.delenv("EMBEDDING_DOC_PREFIX", raising=False)
    rec = {
        "text": "Run the command.",
        "source_file": "guide.md",
        "heading_path": "Guide > Install",
    }
    s = document_input(rec)
    assert s.startswith("title: Install | text: guide.md > Guide > Install")
    assert s.endswith("Run the command.")
    monkeypatch.setenv("CHUNKFLOW_CONTEXTUAL", "0")
    monkeypatch.setenv("EMBEDDING_DOC_PREFIX", "")
    assert document_input(rec) == "Run the command."


def test_embed_query_uses_query_prompt(monkeypatch):
    from chunkflow.embedder.embed import embed_query

    log = []
    monkeypatch.setenv("EMBEDDING_MODEL", "nomic-embed-text")
    monkeypatch.delenv("EMBEDDING_QUERY_PREFIX", raising=False)
    embed_query(_mock_client(log), "how to install")
    assert json.loads(log[0].content)["input"] == ["search_query: how to install"]


def test_retries_transient_errors(monkeypatch):
    monkeypatch.setattr("chunkflow.embedder.embed.time.sleep", lambda s: None)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"embedding": [1.0]}]})

    client = httpx.Client(base_url="http://t", transport=httpx.MockTransport(handler))
    assert _embed_batch(client, ["a"]) == [[1.0]]
    assert calls["n"] == 3
