"""FastAPI application: health + typed stub endpoints."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .config import get_settings
from .models import (
    HealthResponse,
    IndexRequest,
    IndexResponse,
    RetrieveRequest,
    RetrieveResponse,
)
from .pageindex_client import PAGEINDEX_AVAILABLE, PageIndexClient

app = FastAPI(
    title="dogear-engine",
    version="0.1.0",
    summary="Stateless vectorless retrieval over PageIndex + OpenAI.",
)

_settings = get_settings()
_client = PageIndexClient(_settings)


@app.exception_handler(RequestValidationError)
async def validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
  """Render a body-validation failure as 422 without decoding the raw body.

  FastAPI's default handler echoes the offending input back through
  ``jsonable_encoder``, whose ``bytes`` encoder is a strict ``o.decode()``. When
  a caller posts a binary body to these JSON endpoints - a raw PDF, a multipart
  upload - the body is not valid UTF-8, so the *error handler itself* raised
  ``UnicodeDecodeError`` and the caller got an unhandled 500 instead of a typed
  422. Summarizing the bytes keeps the endpoint's typed-failure contract, and
  echoing a multi-megabyte upload back was never useful anyway.
  """
  return JSONResponse(
      status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
      content={
          "detail": jsonable_encoder(
              exc.errors(),
              custom_encoder={bytes: lambda raw: f"<{len(raw)} bytes>"},
          )
      },
  )


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
  """Liveness probe: async and trivially fast - touches no I/O, lock, or LLM.

  Async on purpose so a busy event loop (many in-flight retrieves) can still
  answer in milliseconds; the liveness probe must never kill a merely-busy pod.
  """
  return HealthResponse(
      status="ok",
      model=_settings.model,
      pageindex_available=PAGEINDEX_AVAILABLE,
      openai_key_present=bool(_settings.openai_api_key),
  )


@app.get("/ready")
async def ready() -> dict[str, str]:
  """Readiness probe: reflects capacity to serve, distinct from liveness.

  Ready = configured (PageIndex + key) and not saturated (a retrieve slot is
  free). A saturated node reports 503 + ``Retry-After`` so the load balancer
  sheds traffic, while ``/health`` still reports alive so it is not killed.
  """
  is_ready, reason = _client.readiness()
  if not is_ready:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=reason,
        headers={"Retry-After": "1"},
    )
  return {"status": "ready"}


@app.post("/index", response_model=IndexResponse)
def index(request: IndexRequest) -> IndexResponse:
  """Build a PageIndex tree for one document.

  Accepts exactly one source: a text PDF, a scanned PDF (OCR'd first), or a
  Word document (converted to PDF first). Returns the tree plus, for the
  Word/OCR paths, the produced viewable PDF.
  """
  if request.source_count() != 1:
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=(
            "Provide exactly one of pdf_base64, pdf_path, docx_base64, or "
            "s3_key."
        ),
    )
  return _client.build_tree(request)


@app.post("/retrieve", response_model=RetrieveResponse)
async def retrieve(request: RetrieveRequest) -> RetrieveResponse:
  """Answer a query grounded in the supplied document trees.

  Async: the retrieve path is network-I/O-bound on OpenAI, so awaiting the LLM
  calls lets one process hold many concurrent waits on the event loop instead
  of being capped by the anyio worker-thread pool.
  """
  return await _client.retrieve(request)
