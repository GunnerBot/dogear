"""Engine client contract: ``/index`` must POST the engine's JSON
``IndexRequest`` shape ``{doc_id, pdf_base64}``, not a multipart file (which the
engine 500s on). Asserted against a fake ``httpx.post``."""

import base64

import httpx

from app.engine_client import EngineClient


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def test_index_posts_json_doc_id_and_pdf_base64(monkeypatch):
    captured: dict = {}

    def fake_post(url, *, json=None, timeout=None, **kwargs):
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        captured["kwargs"] = kwargs
        return _FakeResponse({"doc_id": "doc-123", "nodes": [{"id": "root"}]})

    monkeypatch.setattr(httpx, "post", fake_post)

    pdf = b"%PDF-1.4\nbody\n%%EOF\n"
    result = EngineClient(
        "http://engine:8000", index_timeout=600.0, retrieve_timeout=90.0
    ).index("doc-123", pdf)

    assert captured["url"] == "http://engine:8000/index"
    # JSON contract - not multipart (no ``files`` kwarg).
    assert "files" not in captured["kwargs"]
    assert captured["json"] == {
        "doc_id": "doc-123",
        "pdf_base64": base64.b64encode(pdf).decode(),
    }
    # Indexing uses the generous index timeout, not the tight retrieve one.
    assert captured["timeout"] == 600.0
    assert result == {"doc_id": "doc-123", "nodes": [{"id": "root"}]}


def test_index_sends_docx_base64_for_word_upload(monkeypatch):
    """A ``.docx`` filename routes the bytes to ``docx_base64`` (engine converts),
    never ``pdf_base64`` (which would make the engine 500 on non-PDF bytes)."""
    captured: dict = {}

    def fake_post(url, *, json=None, timeout=None, **kwargs):
        captured["json"] = json
        return _FakeResponse({"doc_id": "d", "nodes": []})

    monkeypatch.setattr(httpx, "post", fake_post)

    docx = b"PK\x03\x04 fake docx"
    EngineClient(
        "http://engine:8000", index_timeout=600.0, retrieve_timeout=90.0
    ).index("d", docx, "report.docx")

    assert captured["json"] == {
        "doc_id": "d",
        "docx_base64": base64.b64encode(docx).decode(),
        # The uploaded filename rides along so the engine's catalog names the
        # document instead of showing a bare uuid.
        "title": "report.docx",
    }
    assert "pdf_base64" not in captured["json"]


def test_index_sends_filename_as_title_for_pdf(monkeypatch):
    """``title`` reaches ``/index`` for PDFs too, and is simply absent when the
    caller has no filename (an engine predating the field ignores it either way)."""
    captured: list[dict] = []

    def fake_post(url, *, json=None, timeout=None, **kwargs):
        captured.append(json)
        return _FakeResponse({"doc_id": "d", "nodes": []})

    monkeypatch.setattr(httpx, "post", fake_post)
    engine = EngineClient(
        "http://engine:8000", index_timeout=600.0, retrieve_timeout=90.0
    )

    engine.index("d", b"%PDF-1.4", "RECEIVING LOG - Form Responses 4.pdf")
    engine.index("d", b"%PDF-1.4")

    assert captured[0]["title"] == "RECEIVING LOG - Form Responses 4.pdf"
    assert "title" not in captured[1]


def test_retrieve_posts_passages_alongside_the_trees(monkeypatch):
    """The lexical hits ride on the RetrieveRequest; the engine force-includes
    the documents they name, so this field is the recall guarantee's last hop."""
    import asyncio

    captured: dict = {}

    class _FakeAsyncClient:
        def __init__(self, *, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, *, json=None):
            captured["json"] = json
            return _FakeResponse({"answer": "a", "references": []})

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    trees = [{"doc_id": "d", "nodes": []}]
    passages = [
        {
            "doc_id": "d",
            "page_no": 4,
            "node_id": None,
            "text": "form QS-207-F1",
            "match": "lexical",
        }
    ]
    engine = EngineClient("http://engine:8000")
    asyncio.run(engine.retrieve("q", trees, passages))

    assert captured["json"] == {"query": "q", "trees": trees, "passages": passages}

    # With no lexical hit the field is still sent, so the engine never has to
    # tell "found nothing" apart from "old client".
    asyncio.run(engine.retrieve("q", trees))
    assert captured["json"]["passages"] == []


def test_index_and_retrieve_use_their_own_timeouts(monkeypatch):
    """``index`` gets the index timeout; ``retrieve`` gets the retrieve timeout."""
    import asyncio

    client_timeouts: list[float] = []

    def fake_post(url, *, json=None, timeout=None, **kwargs):
        client_timeouts.append(timeout)
        return _FakeResponse({"doc_id": "d", "nodes": []})

    class _FakeAsyncClient:
        def __init__(self, *, timeout=None):
            client_timeouts.append(timeout)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, *, json=None):
            return _FakeResponse({"answer": "a", "references": []})

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    engine = EngineClient(
        "http://engine:8000", index_timeout=600.0, retrieve_timeout=90.0
    )
    engine.index("doc", b"%PDF-1.4\n%%EOF\n")
    asyncio.run(engine.retrieve("q", [{"doc_id": "d", "nodes": []}]))

    assert client_timeouts == [600.0, 90.0]
