"""HTTP client for the dogear-engine ``/index`` and ``/retrieve`` endpoints.

The engine's typed contract is frozen. ``/index`` takes a PDF and returns the
parsed document tree; ``/retrieve`` takes a query plus candidate trees and
returns ``{answer, references}``. The worker calls ``index`` (sync); the SSE
``/chat`` endpoint calls ``retrieve`` (async, so it can be aborted when the
client disconnects). Tests mock this client, so the real engine need not run.
"""

import base64
from functools import lru_cache

import httpx

from app.config import get_settings


class EngineError(RuntimeError):
    """The engine rejected the request or returned a non-2xx response."""


class EngineClient:
    def __init__(
        self,
        base_url: str,
        index_timeout: float = 600.0,
        retrieve_timeout: float = 90.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        # Indexing is a background job (minutes for a large PDF); retrieval is on
        # the interactive chat path, so the two get separate timeouts.
        self._index_timeout = index_timeout
        self._retrieve_timeout = retrieve_timeout

    def index(
        self, doc_id: str, file_bytes: bytes, filename: str | None = None
    ) -> dict:
        """Sends the uploaded file to ``/index`` and returns the engine response.

        The engine's ``IndexRequest`` is JSON with exactly one base64 source: a
        ``.docx`` upload goes in ``docx_base64`` (the engine converts it to PDF),
        everything else in ``pdf_base64`` (text or scanned PDF - the engine OCRs
        scans). ``doc_id`` is echoed onto the returned tree so downstream
        references map to our document; the response also carries
        ``viewable_pdf_base64`` for converted/OCR'd sources, and ``pages`` (the
        per-page text of the PDF it indexed). ``filename`` also rides along as
        ``title`` so the engine's catalog names the document instead of a bare
        uuid; an engine predating that field ignores it. Raises ``EngineError``
        on any transport or non-2xx response so the worker can mark the job
        failed and retry.
        """
        encoded = base64.b64encode(file_bytes).decode()
        if filename and filename.lower().endswith(".docx"):
            source = {"docx_base64": encoded}
        else:
            source = {"pdf_base64": encoded}
        payload = {"doc_id": doc_id, **source}
        if filename:
            payload["title"] = filename
        try:
            resp = httpx.post(
                f"{self._base_url}/index",
                json=payload,
                timeout=self._index_timeout,
            )
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as exc:
            raise EngineError(str(exc)) from exc

    async def retrieve(
        self, query: str, trees: list[dict], passages: list[dict] | None = None
    ) -> dict:
        """POSTs to ``/retrieve`` and returns ``{answer, references}``.

        ``passages`` carries the api's lexical hits (verbatim page text the
        query's literals were actually found in). The engine force-includes any
        document they name, so a proven match can never be dropped by its
        router. Empty means the lexical search found nothing, which is the old
        behaviour.

        Async so the ``/chat`` stream can cancel an in-flight retrieval when the
        client disconnects: cancelling this coroutine aborts and closes the
        request, leaving no orphan work on the engine's connection.
        """
        try:
            async with httpx.AsyncClient(timeout=self._retrieve_timeout) as client:
                resp = await client.post(
                    f"{self._base_url}/retrieve",
                    json={
                        "query": query,
                        "trees": trees,
                        "passages": passages or [],
                    },
                )
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPError as exc:
            raise EngineError(str(exc)) from exc


@lru_cache
def get_engine() -> EngineClient:
    """FastAPI dependency yielding the engine client; override in tests."""
    settings = get_settings()
    return EngineClient(
        settings.engine_url,
        index_timeout=settings.engine_index_timeout,
        retrieve_timeout=settings.engine_retrieve_timeout,
    )
