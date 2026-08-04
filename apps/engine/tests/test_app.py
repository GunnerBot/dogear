"""Endpoint contract tests plus /index mapping and error paths.

The mapping and error paths are exercised with PageIndex and the LLM mocked,
so these tests need neither a live OpenAI key nor the PageIndex dependency.
"""

import base64
import json
import pathlib
import shutil
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import convert, main, pageindex_client
from app.main import app
from app.pageindex_client import _to_tree_node

client = TestClient(app)

# The one test that OCRs a real scan needs the external CLIs; everywhere else
# they are mocked, so the suite still runs on a bare checkout.
_OCR_TOOLCHAIN = all(
    shutil.which(tool) for tool in ("ocrmypdf", "tesseract", "pdftotext")
)

# Smallest input that clears the %PDF trust-boundary check; PageIndex itself is
# mocked, so no real PDF parsing happens.
_PDF_B64 = base64.b64encode(b"%PDF-1.4 stub").decode()

# What the stubbed description call returns on the /index path.
_STUB_DESCRIPTION = "A one-sentence description of the document."

# Shape PageIndex returns from page_index_main: a doc dict with a nested
# ``structure`` list. Second node has children and no summary to cover both.
_PAGEINDEX_RESULT = {
    "doc_name": "x.pdf",
    "structure": [
        {
            "node_id": "0000",
            "title": "Intro",
            "start_index": 1,
            "end_index": 2,
            "summary": "An introduction.",
        },
        {
            "node_id": "0001",
            "title": "Body",
            "start_index": 3,
            "end_index": 6,
            "nodes": [
                {
                    "node_id": "0002",
                    "title": "Section",
                    "start_index": 3,
                    "end_index": 4,
                }
            ],
        },
    ],
}


def _enable_pageindex(monkeypatch, page_index_main):
  """Force the PageIndex-available path with a mocked page_index_main + key.

  The external converters are stubbed to the text-PDF passthrough default, so
  PDF tests stay hermetic (no libreoffice/tesseract/poppler) and deterministic
  regardless of what is installed on the host. Per-page text extraction is
  stubbed off for the same reason, and page classification is pinned to "every
  page read fine" so no test renders a page; the tests that care override both.
  The description call is stubbed to a fixed sentence so no test touches OpenAI.
  """
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(
      pageindex_client,
      "pageindex",
      SimpleNamespace(page_index_main=page_index_main),
  )
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")
  monkeypatch.setattr(
      pageindex_client.convert, "pdf_page_texts", lambda data, timeout: []
  )
  monkeypatch.setattr(
      pageindex_client.convert,
      "classify_pages",
      lambda data, texts, timeout: [convert.PAGE_TEXT_LAYER] * len(texts),
  )
  monkeypatch.setattr(
      pageindex_client,
      "completion",
      lambda **kwargs: _llm_response(_STUB_DESCRIPTION),
  )


def test_map_node_nests_and_preserves_fields():
  """Unit-test the recursive mapping directly (no network, no PageIndex)."""
  tree = _to_tree_node(_PAGEINDEX_RESULT["structure"][1])
  assert tree.node_id == "0001"
  assert tree.title == "Body"
  assert tree.summary is None  # absent in source -> None
  assert (tree.start_index, tree.end_index) == (3, 6)
  assert len(tree.nodes) == 1
  child = tree.nodes[0]
  assert child.node_id == "0002" and child.title == "Section"
  assert child.nodes == []


def test_map_node_drops_node_text():
  """Node text is not carried into the tree: nothing reads it.

  It was a third copy of the document's bytes, persisted and re-sent to
  /retrieve on every chat turn unread; the real words ride in ``pages``.
  """
  node = _to_tree_node(
      {
          "node_id": "0003",
          "title": "Appendix",
          "start_index": 7,
          "end_index": 7,
          "text": "Form QS-207-F1 Rev. 0 - Calibration Record",
      }
  )
  assert not hasattr(node, "text")
  assert "text" not in node.model_dump()


def test_build_opt_pins_every_option_it_relies_on(monkeypatch):
  """Tree shape is pinned here, not inherited from PageIndex's config.yaml.

  Left unset, a library bump would silently change every tree the service
  produces. Summaries and node text are both off; the doc-description flag is
  pinned off too because the library only honours it with summaries on.
  """
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(
      pageindex_client,
      "ConfigLoader",
      lambda: SimpleNamespace(load=lambda user_opt: user_opt),
  )
  opt = pageindex_client.PageIndexClient._build_opt(main._client._settings)
  assert opt["if_add_node_text"] == "no"
  assert opt["if_add_node_summary"] == "no"
  assert opt["if_add_doc_description"] == "no"
  assert opt["if_add_node_id"] == "yes"  # references cite node_id


def test_index_maps_pageindex_tree(monkeypatch):
  captured = {}

  def fake_main(doc, opt):
    captured["doc"] = doc
    return _PAGEINDEX_RESULT

  _enable_pageindex(monkeypatch, fake_main)
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  body = resp.json()
  assert body["doc_id"] == "d1"
  assert [n["title"] for n in body["nodes"]] == ["Intro", "Body"]
  assert body["nodes"][1]["nodes"][0]["node_id"] == "0002"
  # Titles and page ranges are kept; a summary is not copied even when the
  # library emits one, because summaries are no longer generated.
  assert body["nodes"][0]["summary"] is None
  first = body["nodes"][0]
  assert (first["start_index"], first["end_index"]) == (1, 2)
  # base64 source is handed to PageIndex as a stream, not a path.
  assert captured["doc"].__class__.__name__ == "BytesIO"


def test_index_rejects_invalid_base64(monkeypatch):
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": "not base64!!"})
  assert resp.status_code == 422


def test_index_rejects_non_pdf_bytes(monkeypatch):
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  not_pdf = base64.b64encode(b"just some text").decode()
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": not_pdf})
  assert resp.status_code == 422


def test_index_s3_key_not_implemented(monkeypatch):
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  resp = client.post("/index", json={"doc_id": "d1", "s3_key": "bucket/key.pdf"})
  assert resp.status_code == 501


def test_index_missing_key_returns_503(monkeypatch):
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "")
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 503


def test_index_pageindex_error_returns_502(monkeypatch):
  """With no page text to fall back on, a PageIndex failure stays a typed 502."""

  def boom(doc, opt):
    raise RuntimeError("LLM exploded")

  _enable_pageindex(monkeypatch, boom)  # stubs pdf_page_texts -> []
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 502


# --- regressions: real documents that failed to index -----------------------

# The first bytes of the real acme-guide.pdf that returned 500. Line 2 of a PDF
# header is a deliberately non-ASCII comment, so the body is never valid UTF-8 -
# which is the whole point of this fixture.
_ACME_GUIDE_HEAD = b"%PDF-1.3\n%\xc4\xe5\xf2\xe5\xeb\xa7\xf3\xa0\xd0\xc4\xc6\n3 0 obj\n"

# Real page-1 text of the two documents that returned 502, reduced to the lines
# that carry their rare literals. Whatever tree the engine returns, these words
# have to remain reachable - that is what an index is for.
_FAC_101_F3_PAGES = [
    "Temperature and Humidity Verification Log\nForm Number\nFAC-101-F3\n",
    "Line / asset ID /Area:\nLogbook Control Number\n",
]
_RECEIVING_LOG_PAGES = [
    "DATE RECEIVED   RECEIVER   LOCATION   CATEGORY\n",
    "PO 2503   R 443R805   corn syrup   015670090425\n",
]


def test_index_binary_body_is_422_not_500():
  """A non-JSON body must not crash the validation-error handler.

  Regression for acme-guide.pdf: the api posted the PDF as multipart, and
  FastAPI's default handler echoed the raw body through a strict ``bytes.decode``
  while rendering the 422, raising UnicodeDecodeError *inside the handler* - so
  the caller saw an unhandled 500. No PageIndex mocking: the crash happened
  before the endpoint ever ran.
  """
  resp = client.post(
      "/index",
      files={"file": ("acme-guide.pdf", _ACME_GUIDE_HEAD, "application/pdf")},
  )
  assert resp.status_code == 422
  # The body is summarized, never echoed back or decoded.
  assert "bytes>" in json.dumps(resp.json())


def test_index_unverifiable_structure_falls_back_to_pages(monkeypatch):
  """A form log PageIndex cannot structure still indexes, page by page.

  Regression for the 11-page 'FAC-101-F3 Temperature and Humidity Verification
  Log': its only heading is on page 1, so PageIndex's TOC verification rejects
  the structure outright and its no-TOC fallback dead-ends in
  ``Exception('Processing failed')``. That used to 502 and lose the document.
  """

  def boom(doc, opt):
    raise Exception("Processing failed")

  _enable_pageindex(monkeypatch, boom)
  monkeypatch.setattr(
      pageindex_client.convert,
      "pdf_page_texts",
      lambda data, timeout: _FAC_101_F3_PAGES,
  )
  resp = client.post(
      "/index",
      json={"doc_id": "d1", "pdf_base64": _PDF_B64, "title": "FAC-101-F3.pdf"},
  )
  assert resp.status_code == 200
  nodes = resp.json()["nodes"]
  assert [n["title"] for n in nodes] == ["Page 1", "Page 2"]
  assert [(n["start_index"], n["end_index"]) for n in nodes] == [(1, 1), (2, 2)]
  assert [n["node_id"] for n in nodes] == ["0000", "0001"]  # PageIndex's scheme
  # The form code stays reachable through ``pages``, which is what the caller's
  # lexical index is built from - the tree carries no text.
  assert "FAC-101-F3" in resp.json()["pages"][0]["text"]


def test_index_toc_output_overrun_falls_back_to_pages(monkeypatch):
  """A dense export that overruns the model's output budget still indexes.

  Regression for 'RECEIVING LOG - Form Responses 4.pdf' (9 pages, ~227k chars):
  PageIndex's TOC continuation raises on ``finish reason: max_output_reached``.
  A different root cause from the form log above, same lost document.
  """

  def boom(doc, opt):
    raise Exception("finish reason: max_output_reached")

  _enable_pageindex(monkeypatch, boom)
  monkeypatch.setattr(
      pageindex_client.convert,
      "pdf_page_texts",
      lambda data, timeout: _RECEIVING_LOG_PAGES,
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  body = resp.json()
  assert len(body["nodes"]) == 2
  assert "R 443R805" in body["pages"][1]["text"]
  # The per-page text contract is unchanged by the fallback.
  assert [p["page_no"] for p in body["pages"]] == [1, 2]


# A repetitive log: the same form header on every page, only the values change.
# Modelled on 'EQP-204-F1 Daily Scale Verification' (20 pages), whose measured
# median consecutive-page word Jaccard is 0.974.
_LOG_PAGES = [
    f"Daily Scale Verification Log\nForm EQP-204-F1\nDate 04/{day:02d}/26\n"
    f"Scale ID SC-1  Weight 500 g  Verified by JD\n"
    for day in range(1, 8)
]

# A document with real structure: distinct sections, nothing repeated.
_STRUCTURED_PAGES = [
    "CAPA Report\nProblem Statement\nProduct released out of specification.\n",
    "Root Cause Analysis\nThe scale was not verified before the run.\n",
    "Corrective Action Plan\nRe-train operators on EQP-204-F1.\n",
    "Preventive Action Plan\nAdd a verification gate to the batch record.\n",
    "Closure Verification\nEffectiveness confirmed after two batches.\n",
]


def test_index_repetitive_log_skips_hierarchy_inference(monkeypatch):
  """A detected repetitive log never pays for TOC inference.

  Measured over the real corpus: every such document came back from PageIndex as
  one node per page with an identical title and overlapping page ranges - the
  flat tree it gets here for free, without the LLM calls.
  """
  calls = []
  _enable_pageindex(monkeypatch, lambda doc, opt: calls.append(1))
  monkeypatch.setattr(
      pageindex_client.convert,
      "pdf_page_texts",
      lambda data, timeout: _LOG_PAGES,
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert calls == []  # PageIndex was never called
  nodes = resp.json()["nodes"]
  assert [n["title"] for n in nodes] == [f"Page {i}" for i in range(1, 8)]
  assert [(n["start_index"], n["end_index"]) for n in nodes] == [
      (i, i) for i in range(1, 8)
  ]


def test_index_structured_document_still_gets_its_hierarchy(monkeypatch):
  """The rule must not fire on a document whose sections are real.

  This is the 71% of cases that get a genuinely distinct section title to cite,
  and it is the reason the rule is repetition and not page count.
  """
  calls = []

  def fake_main(doc, opt):
    calls.append(1)
    return _PAGEINDEX_RESULT

  _enable_pageindex(monkeypatch, fake_main)
  monkeypatch.setattr(
      pageindex_client.convert,
      "pdf_page_texts",
      lambda data, timeout: _STRUCTURED_PAGES,
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert calls == [1]  # inference ran
  assert [n["title"] for n in resp.json()["nodes"]] == ["Intro", "Body"]


def test_index_short_document_is_never_treated_as_a_log(monkeypatch):
  """Below the page floor the similarity test is a single noisy sample.

  A two-page form whose pages happen to look alike still gets inference: it is
  cheap there, and it is where the distinct section titles come from.
  """
  calls = []

  def fake_main(doc, opt):
    calls.append(1)
    return _PAGEINDEX_RESULT

  _enable_pageindex(monkeypatch, fake_main)
  monkeypatch.setattr(
      pageindex_client.convert,
      "pdf_page_texts",
      lambda data, timeout: _LOG_PAGES[:2],
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert calls == [1]


def test_index_generates_one_description_per_document(monkeypatch):
  """The router's input is generated at index time, from real page text."""
  seen = {}

  def fake_completion(**kwargs):
    seen["model"] = kwargs["model"]
    seen["prompt"] = kwargs["messages"][-1]["content"]
    return _llm_response("  A CAPA report on an out-of-specification release. ")

  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  monkeypatch.setattr(
      pageindex_client.convert,
      "pdf_page_texts",
      lambda data, timeout: _STRUCTURED_PAGES,
  )
  monkeypatch.setattr(pageindex_client, "completion", fake_completion)
  resp = client.post(
      "/index",
      json={"doc_id": "d1", "pdf_base64": _PDF_B64, "title": "QS-203-F1.pdf"},
  )
  assert resp.status_code == 200
  assert resp.json()["description"] == (
      "A CAPA report on an out-of-specification release."
  )
  # Generated from the document's own words plus its filename, fast model.
  assert "Root Cause Analysis" in seen["prompt"]
  assert "QS-203-F1.pdf" in seen["prompt"]
  assert seen["model"] == main._client._settings.retrieve_aux_model


def test_index_description_failure_does_not_fail_the_index(monkeypatch):
  """One sentence is never worth losing a document over."""

  def boom(**kwargs):
    raise RuntimeError("LLM exploded")

  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  monkeypatch.setattr(
      pageindex_client.convert,
      "pdf_page_texts",
      lambda data, timeout: _STRUCTURED_PAGES,
  )
  monkeypatch.setattr(pageindex_client, "completion", boom)
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert resp.json()["description"] is None
  assert [n["title"] for n in resp.json()["nodes"]] == ["Intro", "Body"]


def test_index_without_page_text_has_no_description(monkeypatch):
  """No page text means nothing to describe - and no wasted LLM call."""
  calls = []
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  monkeypatch.setattr(
      pageindex_client,
      "completion",
      lambda **kwargs: calls.append(1) or _llm_response("x"),
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert resp.json()["description"] is None
  assert calls == []


def test_index_malformed_pageindex_node_returns_502(monkeypatch):
  """A node PageIndex emits with a null title is a typed 502, not a crash.

  The mapping only caught KeyError/TypeError, so pydantic's ValidationError (a
  ValueError) escaped ``build_tree`` and reached the client as a 500.
  """
  malformed = {"structure": [{"node_id": "0000", "title": None,
                              "start_index": 1, "end_index": 1}]}
  _enable_pageindex(monkeypatch, lambda doc, opt: malformed)  # pages -> []
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 502
  assert "Unexpected PageIndex output" in resp.json()["detail"]


def test_index_malformed_node_still_indexes_when_pages_exist(monkeypatch):
  """Malformed output loses the hierarchy, never the document."""
  malformed = {"structure": [{"node_id": "0000", "title": None,
                              "start_index": 1, "end_index": 1}]}
  _enable_pageindex(monkeypatch, lambda doc, opt: malformed)
  monkeypatch.setattr(
      pageindex_client.convert,
      "pdf_page_texts",
      lambda data, timeout: _FAC_101_F3_PAGES,
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert [n["title"] for n in resp.json()["nodes"]] == ["Page 1", "Page 2"]


def test_health_ok():
  resp = client.get("/health")
  assert resp.status_code == 200
  body = resp.json()
  assert body["status"] == "ok"
  assert body["model"]  # a model string is always configured
  assert set(body) == {
      "status",
      "model",
      "pageindex_available",
      "openai_key_present",
  }


def test_index_rejects_no_source():
  resp = client.post("/index", json={"doc_id": "d1"})
  assert resp.status_code == 422


def test_index_rejects_multiple_sources():
  resp = client.post(
      "/index",
      json={"doc_id": "d1", "pdf_path": "/tmp/a.pdf", "s3_key": "k"},
  )
  assert resp.status_code == 422


# --- /index ingestion: format detection (docx / OCR / passthrough) ----------

# Minimal bytes clearing each converter's magic check; converters are mocked,
# so no real .docx or PDF parsing happens.
_DOCX_B64 = base64.b64encode(b"PK\x03\x04 fake docx").decode()
_STUB_PDF_BYTES = b"%PDF-1.4 converted"


def test_index_text_pdf_passthrough_no_viewable(monkeypatch):
  """A text PDF skips OCR and returns no produced viewable PDF (unchanged)."""
  captured = {}

  def fake_main(doc, opt):
    captured["doc"] = doc
    return _PAGEINDEX_RESULT

  _enable_pageindex(monkeypatch, fake_main)  # every page classifies as readable
  ocr_calls = []
  monkeypatch.setattr(
      pageindex_client.convert,
      "ocr_pdf",
      lambda data, timeout, pages=None: ocr_calls.append(pages) or b"%PDF-ocr",
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert resp.json()["viewable_pdf_base64"] is None
  assert ocr_calls == []  # a text PDF is never OCR'd
  assert captured["doc"].__class__.__name__ == "BytesIO"


def test_index_docx_routes_to_conversion(monkeypatch):
  """A .docx source is converted to PDF, indexed, and returned as viewable."""
  captured = {}

  def fake_main(doc, opt):
    captured["doc"] = doc
    return _PAGEINDEX_RESULT

  _enable_pageindex(monkeypatch, fake_main)
  seen = {}

  def fake_convert(data, timeout):
    seen["data"] = data
    return _STUB_PDF_BYTES

  monkeypatch.setattr(pageindex_client.convert, "docx_to_pdf", fake_convert)
  resp = client.post("/index", json={"doc_id": "d1", "docx_base64": _DOCX_B64})
  assert resp.status_code == 200
  body = resp.json()
  assert [n["title"] for n in body["nodes"]] == ["Intro", "Body"]
  # The converted PDF is indexed (as a stream) and returned as the viewable file.
  assert captured["doc"].__class__.__name__ == "BytesIO"
  assert base64.b64decode(body["viewable_pdf_base64"]) == _STUB_PDF_BYTES
  assert seen["data"] == base64.b64decode(_DOCX_B64)  # raw docx bytes handed over


def _stub_classification(monkeypatch, labels):
  """Pin ``classify_pages`` to a fixed per-page verdict (no page rendering)."""
  monkeypatch.setattr(
      pageindex_client.convert,
      "classify_pages",
      lambda data, texts, timeout: list(labels),
  )


def _stub_extraction(monkeypatch, *rounds):
  """Return each of ``rounds`` from successive ``pdf_page_texts`` calls.

  The second call is the re-extraction from the OCR'd PDF, which is where the
  recovered text appears.
  """
  calls = []

  def fake_pages(data, timeout):
    calls.append(data)
    return list(rounds[min(len(calls) - 1, len(rounds) - 1)])

  monkeypatch.setattr(pageindex_client.convert, "pdf_page_texts", fake_pages)
  return calls


def test_index_scanned_pdf_routes_to_ocr(monkeypatch):
  """A PDF with no text layer is OCR'd, and the OCR'd PDF becomes viewable."""
  captured = {}

  def fake_main(doc, opt):
    captured["doc"] = doc
    return _PAGEINDEX_RESULT

  _enable_pageindex(monkeypatch, fake_main)
  # Override the passthrough stubs: report this PDF as image-only throughout.
  _stub_extraction(monkeypatch, ["", ""], ["scanned one", "scanned two"])
  _stub_classification(monkeypatch, [convert.PAGE_NEEDS_OCR] * 2)
  monkeypatch.setattr(
      pageindex_client.convert,
      "ocr_pdf",
      lambda data, timeout, pages=None: _STUB_PDF_BYTES,
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  body = resp.json()
  assert captured["doc"].__class__.__name__ == "BytesIO"
  assert base64.b64decode(body["viewable_pdf_base64"]) == _STUB_PDF_BYTES
  assert [p["source"] for p in body["pages"]] == ["ocr", "ocr"]


def test_index_ocrs_only_the_pages_that_need_it(monkeypatch):
  """OCR is routed per page: three unreadable pages cost three pages of OCR.

  Whole-document OCR for a handful of pages is waste, and re-rasterizing a page
  that already extracted cleanly can only make its text worse - so the pages
  that read fine must stay untouched and keep their own provenance.
  """
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  before = ["readable one", "", "", "readable four", ""]
  after = ["readable one", "scan two", "scan three", "readable four", ""]
  _stub_extraction(monkeypatch, before, after)
  _stub_classification(
      monkeypatch,
      [
          convert.PAGE_TEXT_LAYER,
          convert.PAGE_NEEDS_OCR,
          convert.PAGE_NEEDS_OCR,
          convert.PAGE_TEXT_LAYER,
          convert.PAGE_BLANK,
      ],
  )
  seen = {}

  def fake_ocr(data, timeout, pages=None):
    seen["pages"] = pages
    return _STUB_PDF_BYTES

  monkeypatch.setattr(pageindex_client.convert, "ocr_pdf", fake_ocr)
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert seen["pages"] == [2, 3]  # not the whole 5-page document
  assert [p["source"] for p in resp.json()["pages"]] == [
      "pdftotext",
      "ocr",
      "ocr",
      "pdftotext",
      "blank",  # a page with nothing on it is never sent to OCR
  ]


@pytest.mark.skipif(
    not _OCR_TOOLCHAIN, reason="needs ocrmypdf, tesseract and poppler"
)
def test_index_provenance_never_claims_ocr_for_a_page_ocr_declined(monkeypatch):
  """/index with the real converters: ``source: ocr`` has to mean OCR ran.

  This is the whole ingest against a real two-page scan - no converter mocked -
  because the two halves failed together: ``--skip-text`` declined the page and
  ``_relabel_after_ocr`` then labelled its untouched 6 characters ``ocr``. A
  debugger reading that provenance would look everywhere except at the flags.
  """
  real_texts, real_classify = convert.pdf_page_texts, convert.classify_pages
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  monkeypatch.setattr(pageindex_client.convert, "pdf_page_texts", real_texts)
  monkeypatch.setattr(pageindex_client.convert, "classify_pages", real_classify)
  scan = (
      pathlib.Path(__file__).parent / "data" / "stray_page_number_scan.pdf"
  ).read_bytes()
  resp = client.post(
      "/index",
      json={"doc_id": "d1", "pdf_base64": base64.b64encode(scan).decode()},
  )
  assert resp.status_code == 200
  pages = resp.json()["pages"]
  assert [p["source"] for p in pages] == ["pdftotext", "ocr"]
  # The page labelled ``ocr`` carries what OCR read, not the page number that
  # used to shield it from the run.
  assert "4471-B" in pages[1]["text"]
  assert resp.json()["viewable_pdf_base64"] is not None  # the OCR'd PDF


def test_index_never_ocrs_a_genuinely_blank_page(monkeypatch):
  """A blank page is correct, not broken: OCR must never run for it.

  The blank second page of a two-page form - the one genuinely blank page in
  the real corpus this was measured on - would otherwise be re-OCR'd on every
  single reindex, forever, to produce nothing.
  """
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  _stub_extraction(monkeypatch, ["Check weight per gummies, lot 4471", ""])
  _stub_classification(
      monkeypatch, [convert.PAGE_TEXT_LAYER, convert.PAGE_BLANK]
  )
  ocr_calls = []
  monkeypatch.setattr(
      pageindex_client.convert,
      "ocr_pdf",
      lambda data, timeout, pages=None: ocr_calls.append(pages) or b"%PDF-x",
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert ocr_calls == []
  assert resp.json()["viewable_pdf_base64"] is None  # no new artifact made
  assert [p["source"] for p in resp.json()["pages"]] == ["pdftotext", "blank"]


def test_index_records_ocr_unavailable_instead_of_a_silent_empty_page(
    monkeypatch,
):
  """A page that needed OCR and did not get it says so, and keeps the document.

  Indexing it as an ordinary empty page is the exact silent hole this detection
  exists to close; failing the whole request would lose the readable pages too.
  """
  from fastapi import HTTPException

  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  _stub_extraction(monkeypatch, ["readable page one", ""])
  _stub_classification(
      monkeypatch, [convert.PAGE_TEXT_LAYER, convert.PAGE_NEEDS_OCR]
  )

  def no_ocrmypdf(data, timeout, pages=None):
    raise HTTPException(status_code=503, detail="ocrmypdf is not available.")

  monkeypatch.setattr(pageindex_client.convert, "ocr_pdf", no_ocrmypdf)
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  body = resp.json()
  assert [p["source"] for p in body["pages"]] == [
      "pdftotext",
      "ocr_unavailable",
  ]
  assert body["pages"][0]["text"] == "readable page one"  # nothing else lost


def test_index_records_ocr_failure_distinctly_from_unavailable(monkeypatch):
  """A converter error is a different diagnosis from a missing converter."""
  from fastapi import HTTPException

  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  _stub_extraction(monkeypatch, ["readable page one", ""])
  _stub_classification(
      monkeypatch, [convert.PAGE_TEXT_LAYER, convert.PAGE_NEEDS_OCR]
  )

  def ocr_blows_up(data, timeout, pages=None):
    raise HTTPException(status_code=422, detail="Conversion failed: bad page")

  monkeypatch.setattr(pageindex_client.convert, "ocr_pdf", ocr_blows_up)
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert [p["source"] for p in resp.json()["pages"]] == [
      "pdftotext",
      "ocr_failed",
  ]


def test_index_ocr_failure_on_a_wholly_unreadable_pdf_still_raises(monkeypatch):
  """No readable page is left, so there is nothing to return but the error."""
  from fastapi import HTTPException

  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  _stub_extraction(monkeypatch, ["", ""])
  _stub_classification(monkeypatch, [convert.PAGE_NEEDS_OCR] * 2)

  def no_ocrmypdf(data, timeout, pages=None):
    raise HTTPException(status_code=503, detail="ocrmypdf is not available.")

  monkeypatch.setattr(pageindex_client.convert, "ocr_pdf", no_ocrmypdf)
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 503


def test_index_records_ocr_that_recovered_nothing(monkeypatch):
  """OCR ran and found nothing: say so, rather than shipping a mystery blank."""
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  # OCR runs and the page still comes back with nothing on it.
  _stub_extraction(
      monkeypatch, ["readable page one", ""], ["readable page one", ""]
  )
  _stub_classification(
      monkeypatch, [convert.PAGE_TEXT_LAYER, convert.PAGE_NEEDS_OCR]
  )
  monkeypatch.setattr(
      pageindex_client.convert,
      "ocr_pdf",
      lambda data, timeout, pages=None: _STUB_PDF_BYTES,
  )
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  assert [p["source"] for p in resp.json()["pages"]] == [
      "pdftotext",
      "ocr_empty",
  ]


def test_index_rejects_docx_and_pdf_together():
  resp = client.post(
      "/index",
      json={"doc_id": "d1", "pdf_base64": _PDF_B64, "docx_base64": _DOCX_B64},
  )
  assert resp.status_code == 422


def test_index_corrupt_docx_returns_422(monkeypatch):
  """Non-.docx bytes are rejected 422 by the magic check, no LibreOffice call."""
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  not_docx = base64.b64encode(b"not a zip at all").decode()
  resp = client.post("/index", json={"doc_id": "d1", "docx_base64": not_docx})
  assert resp.status_code == 422


def test_index_conversion_failure_returns_typed_error(monkeypatch):
  """A converter HTTPException (e.g. LibreOffice failure) propagates, no crash."""
  from fastapi import HTTPException

  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)

  def boom(data, timeout):
    raise HTTPException(status_code=422, detail="Conversion failed: bad doc")

  monkeypatch.setattr(pageindex_client.convert, "docx_to_pdf", boom)
  resp = client.post("/index", json={"doc_id": "d1", "docx_base64": _DOCX_B64})
  assert resp.status_code == 422
  assert "Conversion failed" in resp.json()["detail"]


def test_index_pages_are_extracted_from_the_ocrd_pdf(monkeypatch):
  """Page text comes from the indexed PDF, 1-based and page-aligned."""
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  monkeypatch.setattr(
      pageindex_client.convert,
      "ocr_pdf",
      lambda data, timeout, pages=None: _STUB_PDF_BYTES,
  )
  calls = _stub_extraction(
      monkeypatch, ["", "", ""], ["Form QS-207-F1", "", "third page"]
  )
  _stub_classification(monkeypatch, [convert.PAGE_NEEDS_OCR] * 3)
  resp = client.post(
      "/index",
      json={"doc_id": "d1", "pdf_base64": _PDF_B64, "title": "scan.pdf"},
  )
  assert resp.status_code == 200
  body = resp.json()
  # The OCR'd PDF is the one extracted from, not the original upload, so page
  # numbers line up with the tree and the viewable PDF.
  assert calls[-1] == _STUB_PDF_BYTES
  assert body["pages"] == [
      {"page_no": 1, "text": "Form QS-207-F1", "source": "ocr"},
      # Blank page kept: it holds the alignment, and OCR finding nothing on a
      # page it was asked to read is a result worth recording.
      {"page_no": 2, "text": "", "source": "ocr_empty"},
      {"page_no": 3, "text": "third page", "source": "ocr"},
  ]
  assert body["title"] == "scan.pdf"  # the filename echoes back


def test_index_pages_are_extracted_from_the_converted_pdf(monkeypatch):
  """The Word path extracts from the converted PDF, never the .docx bytes."""
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  monkeypatch.setattr(
      pageindex_client.convert,
      "docx_to_pdf",
      lambda data, timeout: _STUB_PDF_BYTES,
  )
  seen = {}

  def fake_pages(data, timeout):
    seen["data"] = data
    return ["converted page one"]

  monkeypatch.setattr(pageindex_client.convert, "pdf_page_texts", fake_pages)
  resp = client.post("/index", json={"doc_id": "d1", "docx_base64": _DOCX_B64})
  assert resp.status_code == 200
  assert seen["data"] == _STUB_PDF_BYTES
  assert resp.json()["pages"] == [
      {"page_no": 1, "text": "converted page one", "source": "pdftotext"}
  ]


def test_index_without_title_stays_backward_compatible(monkeypatch):
  """No title and no extractable page text: the old shape, unchanged."""
  _enable_pageindex(monkeypatch, lambda doc, opt: _PAGEINDEX_RESULT)
  resp = client.post("/index", json={"doc_id": "d1", "pdf_base64": _PDF_B64})
  assert resp.status_code == 200
  body = resp.json()
  assert body["title"] is None
  assert body["pages"] == []


def test_pdf_page_texts_splits_on_form_feed(monkeypatch):
  """Unit: form feeds become one entry per page, with no trailing blank."""
  from app import convert

  monkeypatch.setattr(convert, "_resolve", lambda *names: "/usr/bin/pdftotext")
  monkeypatch.setattr(
      convert,
      "_run",
      lambda cmd, timeout, data=None: b"page one\f\fpage three\f",
  )
  assert convert.pdf_page_texts(b"%PDF", timeout=5) == [
      "page one",
      "",
      "page three",
  ]


def test_pdf_page_texts_without_poppler_returns_no_pages(monkeypatch):
  """Missing pdftotext degrades to no page text, never a failed index."""
  from app import convert

  monkeypatch.setattr(convert, "_resolve", lambda *names: None)
  assert convert.pdf_page_texts(b"%PDF", timeout=5) == []


def _pgm(width: int, height: int, dark_pixels: int) -> bytes:
  """Build the grayscale PGM pdftoppm writes, with N pixels of ink in it."""
  pixels = b"\x00" * dark_pixels + b"\xff" * (width * height - dark_pixels)
  return f"P5\n{width} {height}\n255\n".encode() + pixels


def test_ink_fraction_reads_a_rendered_page(monkeypatch):
  """Unit: dark pixels are counted against the page, whatever the page size."""
  from app import convert

  monkeypatch.setattr(convert, "_resolve", lambda *names: "/usr/bin/pdftoppm")
  monkeypatch.setattr(
      convert, "_run", lambda cmd, timeout, data=None: _pgm(100, 100, 250)
  )
  assert convert.page_ink_fraction(b"%PDF", 1, timeout=5) == 0.025


def test_classify_pages_separates_blank_from_unreadable(monkeypatch):
  """The rule the whole feature turns on, at the two edges that matter.

  Text carries the page; with no text, ink decides. A page with marks and no
  words is a scan or a failed extraction and must be OCR'd; a page with
  neither is correctly empty and must not be, or it is re-OCR'd on every
  reindex forever for nothing.
  """
  from app import convert

  # Blank: rendered, no ink at all (measured: the corpus' one blank page).
  # Unreadable: an ordinary page's worth of marks, no extractable text.
  ink = {1: 0.0, 2: 0.0169}
  monkeypatch.setattr(
      convert, "page_ink_fraction", lambda data, page, timeout: ink[page]
  )
  assert convert.classify_pages(b"%PDF", ["", ""], timeout=5) == [
      convert.PAGE_BLANK,
      convert.PAGE_NEEDS_OCR,
  ]


def test_classify_pages_believes_a_page_that_carries_words(monkeypatch):
  """A readable page is never rendered: the probe costs nothing on text PDFs."""
  from app import convert

  def never(data, page, timeout):
    raise AssertionError("a page with text must not be rendered")

  monkeypatch.setattr(convert, "page_ink_fraction", never)
  assert convert.classify_pages(
      b"%PDF", ["Form QS-207-F1 Rev. 0"], timeout=5
  ) == [convert.PAGE_TEXT_LAYER]


def test_classify_pages_treats_an_unmeasurable_page_as_needing_ocr(monkeypatch):
  """Unknown is not blank. Without the probe, keep the page in the OCR set.

  Guessing "blank" on a page we could not render would drop a customer's
  scanned page silently, which is the failure this detection exists to remove.
  """
  from app import convert

  monkeypatch.setattr(
      convert, "page_ink_fraction", lambda data, page, timeout: None
  )
  assert convert.classify_pages(b"%PDF", [""], timeout=5) == [
      convert.PAGE_NEEDS_OCR
  ]


def _capture_ocr_cmd(monkeypatch, pages):
  """Run ``ocr_pdf`` with the CLI stubbed and return the argv it built."""
  from app import convert

  seen = {}

  def fake_run(cmd, timeout, data=None):
    seen["cmd"] = cmd
    return b"%PDF-ocr"

  monkeypatch.setattr(convert, "_resolve", lambda *names: "/usr/bin/ocrmypdf")
  monkeypatch.setattr(convert, "_run", fake_run)
  convert.ocr_pdf(b"%PDF", timeout=5, pages=pages)
  return seen["cmd"]


def test_ocr_pdf_restricts_the_run_to_the_requested_pages(monkeypatch):
  """Unit: only the listed pages are handed to ocrmypdf, not the document."""
  cmd = _capture_ocr_cmd(monkeypatch, [2, 3, 9])
  assert cmd[cmd.index("--pages") + 1] == "2,3,9"


def test_ocr_pdf_forces_ocr_rather_than_skipping_pages_that_have_any_text(
    monkeypatch,
):
  """The trigger and the treatment must agree on what "unreadable" means.

  A page is selected for OCR at under 16 characters, but ``--skip-text`` skips
  every page that has *any* text - so a scan carrying a stray page number was
  selected and then silently declined, and got recorded as OCR'd regardless.
  ``--pages`` already restricts the run to pages we judged unreadable, so the
  guard is redundant as well as wrong.
  """
  cmd = _capture_ocr_cmd(monkeypatch, [2])
  assert "--force-ocr" in cmd
  assert "--skip-text" not in cmd


def test_ocr_pdf_sets_a_resolution_floor_and_straightens_the_page(monkeypatch):
  """Tesseract is tuned for ~300 dpi; a 150-200 dpi scan must be lifted to it.

  Measured on real corpus pages re-rendered as scans, the floor recovers
  27/47 -> 41/47 identifiers at 150 dpi and 34/47 -> 42/47 at 200; deskew
  rescues a 3-degree feeder skew (25/47 -> 37/47) and orientation detection a
  sideways page (0/47 -> 15/47). See ``convert._OCR_FLAGS`` for the full table.
  """
  cmd = _capture_ocr_cmd(monkeypatch, [1])
  assert cmd[cmd.index("--oversample") + 1] == "300"
  assert "--deskew" in cmd
  assert "--rotate-pages" in cmd


@pytest.mark.skipif(
    not _OCR_TOOLCHAIN, reason="needs ocrmypdf, tesseract and poppler"
)
def test_ocr_reads_a_scanned_page_behind_a_stray_page_number():
  """End to end, on a real scan: 6 characters of text must not shield a page.

  ``tests/data/stray_page_number_scan.pdf`` is a two-page PDF - page 1 an
  ordinary text page, page 2 a 200 dpi image-only render of a form whose only
  real text is the page number "Page 2". That is the case the previous flags
  got wrong: classification sends page 2 to OCR, ``--skip-text`` declined it,
  and the words on it stayed invisible to every search while the page was
  recorded as OCR'd. It is also the check that OCR leaves a readable page
  exactly as it found it.
  """
  from app import convert

  data = (
      pathlib.Path(__file__).parent / "data" / "stray_page_number_scan.pdf"
  ).read_bytes()
  before = convert.pdf_page_texts(data, timeout=60)
  assert len(before) == 2
  # The precondition the old sample never covered: not zero characters, but a
  # handful - inside the 1-15 window --skip-text protects.
  assert 0 < len(before[1].strip()) < convert._MIN_PAGE_TEXT_CHARS
  assert convert.classify_pages(data, before, timeout=60) == [
      convert.PAGE_TEXT_LAYER,
      convert.PAGE_NEEDS_OCR,
  ]

  after = convert.pdf_page_texts(
      convert.ocr_pdf(data, timeout=300, pages=[2]), timeout=60
  )
  assert len(after) == 2
  assert after[0] == before[0]  # the readable page is untouched
  # The words the stray page number was hiding, including the identifiers the
  # product exists to find.
  recovered = " ".join(after[1].split())
  for needle in ("QS-203-F1", "4471-B", "ABC-2210-CAP"):
    assert needle in recovered


def test_run_maps_spawn_failure_to_503(monkeypatch):
  """A failed fork is a retryable 503, not an unhandled crash.

  Under a burst of concurrent ingests the OS can refuse a new process (EAGAIN)
  or a new descriptor (EMFILE). ``subprocess.run`` then raises OSError before
  the converter ever starts, which used to escape ``/index`` untyped.
  """
  from fastapi import HTTPException

  import pytest

  from app import convert

  def no_slots(*args, **kwargs):
    raise BlockingIOError(11, "Resource temporarily unavailable")

  monkeypatch.setattr(convert.subprocess, "run", no_slots)
  with pytest.raises(HTTPException) as exc:
    convert._run(["/usr/bin/pdftotext", "-", "-"], timeout=5, data=b"%PDF")
  assert exc.value.status_code == 503
  assert exc.value.headers["Retry-After"] == "5"


def test_convert_docx_rejects_non_docx_bytes():
  """Unit: docx_to_pdf refuses non-ZIP bytes without spawning LibreOffice."""
  from fastapi import HTTPException

  import pytest

  from app import convert

  with pytest.raises(HTTPException) as exc:
    convert.docx_to_pdf(b"plain text, not a zip", timeout=5)
  assert exc.value.status_code == 422


# --- /retrieve ---------------------------------------------------------------

# A node carrying the answer plus a sibling that does not, so reference mapping
# has something real to hit and something to leave out.
_TREE_D1 = {
    "doc_id": "d1",
    "description": "A customer handbook covering refunds and returns.",
    "nodes": [
        {
            "node_id": "n1",
            "title": "Intro",
            "start_index": 1,
            "end_index": 2,
            "summary": "Overview of the handbook.",
            "nodes": [],
        },
        {
            "node_id": "n2",
            "title": "Refunds",
            "start_index": 3,
            "end_index": 5,
            "summary": "Refunds are issued within 30 days of purchase.",
            "nodes": [],
        },
    ],
}
_TREE_D2 = {
    "doc_id": "d2",
    "description": "A shipping policy sheet stating dispatch times.",
    "nodes": [
        {
            "node_id": "m1",
            "title": "Shipping",
            "start_index": 1,
            "end_index": 4,
            "summary": "Orders ship in two business days.",
            "nodes": [],
        }
    ],
}


def _llm_response(content):
  """Wrap a string in litellm's ModelResponse shape (choices[0].message.content)."""
  return SimpleNamespace(
      choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
  )


def _enable_llm(monkeypatch, fake):
  """Force the retrieve path with a mocked async ``acompletion`` + key.

  ``fake(model, prompt)`` keeps the simple sync signature the tests use; the
  patched litellm ``acompletion`` extracts the prompt from ``messages`` and
  wraps ``fake``'s returned string in a ModelResponse (a raise propagates).
  """
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)

  async def _acompletion(model, messages, **kwargs):
    return _llm_response(fake(model, messages[-1]["content"]))

  monkeypatch.setattr(pageindex_client, "acompletion", _acompletion)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")


def test_retrieve_empty_trees_short_circuit():
  """No indexed sections -> deterministic answer, no LLM, no key needed."""
  resp = client.post(
      "/retrieve",
      json={
          "query": "what is the refund policy?",
          "trees": [{"doc_id": "d1", "nodes": []}],
      },
  )
  assert resp.status_code == 200
  body = resp.json()
  assert body["references"] == []
  assert "no indexed sections" in body["answer"]


def test_retrieve_maps_references_to_real_nodes(monkeypatch):
  """Answer step cites a real node (mapped to its page range) and drops a fake."""
  def fake(model, prompt):
    return json.dumps(
        {
            "answer": "Refunds are issued within 30 days.",
            "references": [
                {"doc_id": "d1", "node_id": "n2"},
                {"doc_id": "d1", "node_id": "ghost"},  # hallucinated -> dropped
            ],
        }
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve",
      json={"query": "what is the refund policy?", "trees": [_TREE_D1]},
  )
  assert resp.status_code == 200
  body = resp.json()
  assert body["answer"] == "Refunds are issued within 30 days."
  assert body["references"] == [
      {
          "doc_id": "d1",
          "node_id": "n2",
          "page_start": 3,
          "page_end": 5,
          "snippet": "Refunds are issued within 30 days of purchase.",
      }
  ]


def test_retrieve_single_tree_skips_router(monkeypatch):
  """One tree needs no routing: no router call (only answer + follow-ups)."""
  calls = []

  def fake(model, prompt):
    calls.append(prompt)
    return json.dumps({"answer": "ok", "references": []})

  _enable_llm(monkeypatch, fake)
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  assert not any("document router" in p for p in calls)


def test_retrieve_splits_models_across_substeps(monkeypatch):
  """Router + follow-ups run on the fast aux model; the answer on the reasoning model."""
  by_role = {}

  def fake(model, prompt):
    if "document router" in prompt:
      by_role["router"] = model
      return json.dumps({"doc_ids": ["d1", "d2"]})
    if "follow-up" in prompt.lower():
      by_role["followup"] = model
      return json.dumps({"follow_ups": ["next?"]})
    by_role["answer"] = model
    return json.dumps({"answer": "a", "references": []})

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve", json={"query": "q", "trees": [_TREE_D1, _TREE_D2]}
  )
  assert resp.status_code == 200
  settings = main._client._settings
  assert settings.retrieve_aux_model != settings.retrieve_model
  assert by_role["router"] == settings.retrieve_aux_model
  assert by_role["followup"] == settings.retrieve_aux_model
  assert by_role["answer"] == settings.retrieve_model
  assert resp.json()["follow_ups"] == ["next?"]


def test_retrieve_router_selects_subset(monkeypatch):
  """Router picks d2; the answer step then sees only d2's sections."""
  seen = {}

  def fake(model, prompt):
    if "document router" in prompt:
      seen["router"] = prompt
      return json.dumps({"doc_ids": ["d2"]})
    seen["answer"] = prompt
    return json.dumps(
        {
            "answer": "Two business days.",
            "references": [{"doc_id": "d2", "node_id": "m1"}],
        }
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve",
      json={"query": "how fast is shipping?", "trees": [_TREE_D1, _TREE_D2]},
  )
  assert resp.status_code == 200
  # Router saw both docs; answer step was scoped to the selected doc only.
  assert "d1" in seen["router"] and "d2" in seen["router"]
  assert "[doc d2]" in seen["answer"] and "[doc d1]" not in seen["answer"]
  refs = resp.json()["references"]
  assert [r["node_id"] for r in refs] == ["m1"]


def test_retrieve_router_reads_descriptions_not_node_summaries(monkeypatch):
  """The router prompt carries one description per doc, not a line per node.

  Measured over a real customer's 32-document corpus the node catalog was 172,831
  tokens per question - past the router model's context window, so the call was
  failing and silently falling back to searching everything.
  """
  seen = {}

  def fake(model, prompt):
    if "document router" in prompt:
      seen["router"] = prompt
      return json.dumps({"doc_ids": ["d1"]})
    return json.dumps({"answer": "a", "references": []})

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve", json={"query": "q", "trees": [_TREE_D1, _TREE_D2]}
  )
  assert resp.status_code == 200
  router = seen["router"]
  assert _TREE_D1["description"] in router
  assert _TREE_D2["description"] in router
  # No per-node lines: neither node titles nor their summaries reach the router.
  assert "Refunds" not in router
  assert "Refunds are issued within 30 days of purchase." not in router


def test_retrieve_routes_undescribed_document_in_unconditionally(monkeypatch):
  """A document indexed before descriptions existed is searched, not dropped.

  There is nothing to route it on, so it is omitted from the catalog and then
  selected regardless of what the router picks. It self-heals when the document
  is re-indexed.
  """
  seen = {}
  legacy = {k: v for k, v in _TREE_D2.items() if k != "description"}

  def fake(model, prompt):
    if "document router" in prompt:
      seen["router"] = prompt
      return json.dumps({"doc_ids": ["d1"]})  # router never picks d2
    seen["answer"] = prompt
    return json.dumps({"answer": "a", "references": []})

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve", json={"query": "q", "trees": [_TREE_D1, legacy]}
  )
  assert resp.status_code == 200
  # d2 is not offered to the router at all...
  assert "doc_id: d2" not in seen["router"]
  # ...and reaches the answer step anyway.
  assert "[doc d1]" in seen["answer"] and "[doc d2]" in seen["answer"]


def test_retrieve_skips_the_router_when_no_tree_is_described(monkeypatch):
  """An all-legacy corpus routes on nothing, so it spends no LLM call trying."""
  prompts = []

  def fake(model, prompt):
    prompts.append(prompt)
    return json.dumps({"answer": "a", "references": []})

  _enable_llm(monkeypatch, fake)
  legacy = [
      {k: v for k, v in tree.items() if k != "description"}
      for tree in (_TREE_D1, _TREE_D2)
  ]
  resp = client.post("/retrieve", json={"query": "q", "trees": legacy})
  assert resp.status_code == 200
  assert not any("document router" in p for p in prompts)


def test_retrieve_router_failure_falls_back_to_all(monkeypatch):
  """Unparseable router output must not fail retrieval: search all trees."""
  def fake(model, prompt):
    if "document router" in prompt:
      return "not json at all"
    # Answer step should see both docs since routing fell back.
    assert "[doc d1]" in prompt and "[doc d2]" in prompt
    return json.dumps({"answer": "a", "references": []})

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve",
      json={"query": "q", "trees": [_TREE_D1, _TREE_D2]},
  )
  assert resp.status_code == 200


def test_retrieve_missing_key_returns_503(monkeypatch):
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "")
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 503


def test_retrieve_pageindex_unavailable_returns_503(monkeypatch):
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", False)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 503


def test_retrieve_llm_error_returns_502(monkeypatch):
  def boom(model, prompt):
    raise RuntimeError("LLM exploded")

  _enable_llm(monkeypatch, boom)
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 502


def test_retrieve_unparseable_answer_returns_502(monkeypatch):
  _enable_llm(monkeypatch, lambda model, prompt: "definitely not json")
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 502


def test_retrieve_tolerates_null_fields(monkeypatch):
  """A null answer/references from the model must not crash the endpoint."""
  _enable_llm(
      monkeypatch,
      lambda model, prompt: json.dumps({"answer": None, "references": None}),
  )
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  body = resp.json()
  assert body["answer"] == ""
  assert body["references"] == []
  # New fields degrade gracefully: no cited nodes -> no read_pages, no follow-ups.
  assert body["follow_ups"] == []
  assert [s["type"] for s in body["trace"]] == ["read_structure"]


# --- /retrieve: filename + lexical passages ---------------------------------

_TREE_D1_TITLED = dict(_TREE_D1, title="QS-207-F1 Calibration Log.pdf")

# A hit the caller's lexical search already proved: the literal is on page 4 of
# d1, which reasoning over titles and summaries alone would never surface.
_PASSAGE_D1 = {
    "doc_id": "d1",
    "page_no": 4,
    "node_id": "n2",
    "text": "Form QS-207-F1 Rev. 0 - retain completed logs for seven years.",
    "match": "lexical",
}


def _capture_answer_prompt(monkeypatch, router_doc_ids=None):
  """Mock the LLM and return a dict that will hold the answer step's prompt."""
  seen = {}

  def fake(model, prompt):
    if "document router" in prompt:
      seen["router"] = prompt
      return json.dumps({"doc_ids": router_doc_ids or []})
    if "follow-up" in prompt.lower():
      return json.dumps({"follow_ups": []})
    seen["answer"] = prompt
    return json.dumps({"answer": "ok", "references": []})

  _enable_llm(monkeypatch, fake)
  return seen


def test_retrieve_title_reaches_both_prompts(monkeypatch):
  """The filename is rendered for the router and the answer step alike."""
  seen = _capture_answer_prompt(monkeypatch, router_doc_ids=["d1", "d2"])
  resp = client.post(
      "/retrieve",
      json={"query": "QS-207-F1?", "trees": [_TREE_D1_TITLED, _TREE_D2]},
  )
  assert resp.status_code == 200
  assert "QS-207-F1 Calibration Log.pdf" in seen["router"]
  assert "QS-207-F1 Calibration Log.pdf" in seen["answer"]


def test_retrieve_passage_doc_survives_router_omission(monkeypatch):
  """A passage is proof: its doc survives a router that drops it."""
  seen = _capture_answer_prompt(monkeypatch, router_doc_ids=["d2"])
  resp = client.post(
      "/retrieve",
      json={
          "query": "what is QS-207-F1?",
          "trees": [_TREE_D1, _TREE_D2],
          "passages": [_PASSAGE_D1],
      },
  )
  assert resp.status_code == 200
  # The router picked d2 only; d1 is forced back in by its passage.
  assert "[doc d1]" in seen["answer"] and "[doc d2]" in seen["answer"]


def test_retrieve_answer_prompt_carries_verbatim_passage_text(monkeypatch):
  """The answer step sees the real words and their page, not just summaries."""
  seen = _capture_answer_prompt(monkeypatch)
  resp = client.post(
      "/retrieve",
      json={
          "query": "how long are QS-207-F1 logs kept?",
          "trees": [_TREE_D1_TITLED],
          "passages": [_PASSAGE_D1],
      },
  )
  assert resp.status_code == 200
  prompt = seen["answer"]
  assert _PASSAGE_D1["text"] in prompt
  assert "page 4" in prompt
  assert "QS-207-F1 Calibration Log.pdf" in prompt  # block is labelled by file
  # Excerpts lead the prompt; the structural section lines still follow.
  assert prompt.index("Excerpts:") < prompt.index("Sections:")


def test_retrieve_without_passages_has_no_excerpt_block(monkeypatch):
  """Backward compatible: no passages -> the prompt is the one sent today."""
  seen = _capture_answer_prompt(monkeypatch)
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  assert "Excerpts:" not in seen["answer"]


def test_retrieve_passage_budget_drops_whole_passages(monkeypatch):
  """Overflow drops passages intact; it must never slice one mid-literal.

  The caller already clips each passage around its own match, so re-cutting the
  raw text here can amputate the very literal the passage exists to carry, with
  no error anywhere. A passage is either rendered whole or not at all.
  """
  seen = _capture_answer_prompt(monkeypatch)
  budget = pageindex_client._PASSAGE_CHAR_BUDGET
  needle = "LOT-4417-QS"
  # Second passage cannot fit; its needle must not survive as a fragment.
  resp = client.post(
      "/retrieve",
      json={
          "query": "q",
          "trees": [_TREE_D1],
          "passages": [
              dict(_PASSAGE_D1, text="Z" * (budget - 10)),
              dict(_PASSAGE_D1, text="Y" * 100 + needle),
          ],
      },
  )
  assert resp.status_code == 200
  prompt = seen["answer"]
  assert prompt.count("Z") == budget - 10  # first passage rendered whole
  assert "Y" * 100 not in prompt  # second dropped entirely, not truncated
  assert needle not in prompt
  # And the whole excerpt block still respects the budget.
  excerpts = prompt.split("Excerpts:")[1].split("Question:")[0]
  assert len(excerpts) < budget + 500  # + the per-block labels


def test_retrieve_passages_override_the_empty_tree_short_circuit(monkeypatch):
  """A tree with no nodes but a proven passage still reaches the answer step."""
  seen = _capture_answer_prompt(monkeypatch)
  resp = client.post(
      "/retrieve",
      json={
          "query": "what is QS-207-F1?",
          "trees": [{"doc_id": "d1", "nodes": []}],
          "passages": [_PASSAGE_D1],
      },
  )
  assert resp.status_code == 200
  assert _PASSAGE_D1["text"] in seen["answer"]


import re

_CITE_MARKER = re.compile(r"\[\[cite:([^\]]+)\]\]")


def test_retrieve_answer_is_markdown_with_inline_citations(monkeypatch):
  """Answer keeps markdown + inline markers; every marker maps to references."""
  answer_md = (
      "## Refund policy\n\n"
      "- **Refunds** are issued within **30 days** of purchase. [[cite:n2]]\n"
  )

  def fake(model, prompt):
    return json.dumps(
        {"answer": answer_md, "references": [{"doc_id": "d1", "node_id": "n2"}]}
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve",
      json={"query": "what is the refund policy?", "trees": [_TREE_D1]},
  )
  assert resp.status_code == 200
  body = resp.json()
  # Markdown structure preserved.
  assert "## Refund policy" in body["answer"]
  assert "**Refunds**" in body["answer"]
  assert "- " in body["answer"]
  # Inline markers present and every one resolves to a returned reference.
  cited = set(_CITE_MARKER.findall(body["answer"]))
  assert cited == {"n2"}
  ref_ids = {r["node_id"] for r in body["references"]}
  assert cited <= ref_ids


def test_retrieve_promotes_inline_only_citation_to_references(monkeypatch):
  """A marker for a real node absent from the model's list still appears in refs."""
  def fake(model, prompt):
    # References list omits n2; only the inline marker cites it.
    return json.dumps(
        {"answer": "Refunds within 30 days. [[cite:n2]]", "references": []}
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve",
      json={"query": "refunds?", "trees": [_TREE_D1]},
  )
  assert resp.status_code == 200
  body = resp.json()
  assert "[[cite:n2]]" in body["answer"]
  assert [r["node_id"] for r in body["references"]] == ["n2"]


def test_retrieve_strips_marker_for_unknown_node(monkeypatch):
  """A marker citing a non-supplied node is dropped; no crash, no phantom ref."""
  def fake(model, prompt):
    return json.dumps(
        {"answer": "Grounded. [[cite:n2]] Made up. [[cite:ghost]]",
         "references": []}
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve",
      json={"query": "q", "trees": [_TREE_D1]},
  )
  assert resp.status_code == 200
  body = resp.json()
  assert "[[cite:ghost]]" not in body["answer"]
  assert "[[cite:n2]]" in body["answer"]
  cited = set(_CITE_MARKER.findall(body["answer"]))
  ref_ids = {r["node_id"] for r in body["references"]}
  assert cited <= ref_ids
  assert "ghost" not in ref_ids


def test_retrieve_answer_prompt_instructs_sparse_citation(monkeypatch):
  """Answer prompt must tell the model to cite sparingly, one marker per claim."""
  seen = {}

  def fake(model, prompt):
    if "follow-up" not in prompt.lower():  # the concurrent aux call is separate
      seen["prompt"] = prompt
    return json.dumps({"answer": "ok", "references": []})

  _enable_llm(monkeypatch, fake)
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  prompt = seen["prompt"].lower()
  assert "cite sparingly" in prompt
  assert "at most one" in prompt
  assert "never repeat the same" in prompt
  # The old permissive instruction must be gone.
  assert "may carry more than one marker" not in prompt


def test_retrieve_dedupes_repeated_same_node_markers(monkeypatch):
  """Over-citing one node collapses to a single inline marker and one reference."""
  def fake(model, prompt):
    return json.dumps(
        {
            "answer": (
                "Refunds in 30 days. [[cite:n2]] [[cite:n2]] "
                "More on refunds. [[cite:n2]]"
            ),
            "references": [],
        }
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  body = resp.json()
  assert body["answer"].count("[[cite:n2]]") == 1
  assert [r["node_id"] for r in body["references"]] == ["n2"]


def test_retrieve_references_full_while_inline_sparse(monkeypatch):
  """references is the complete relevant set; inline markers stay the sparse few."""
  def fake(model, prompt):
    # Model returns a full references list (both sections) but only one inline
    # marker - the curated, sparse citation for the Sources panel vs the answer.
    return json.dumps(
        {
            "answer": "Refunds are issued within 30 days. [[cite:n2]]",
            "references": [
                {"doc_id": "d1", "node_id": "n1"},
                {"doc_id": "d1", "node_id": "n2"},
            ],
        }
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post("/retrieve", json={"query": "refunds?", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  body = resp.json()
  # Sources panel gets the full set...
  assert {r["node_id"] for r in body["references"]} == {"n1", "n2"}
  # ...but only the single curated marker appears inline.
  assert set(_CITE_MARKER.findall(body["answer"])) == {"n2"}


def test_retrieve_answer_prompt_asks_for_full_references(monkeypatch):
  """Prompt must decouple: sparse inline markers, but a COMPLETE references list."""
  seen = {}

  def fake(model, prompt):
    if "follow-up" not in prompt.lower():  # the concurrent aux call is separate
      seen["prompt"] = prompt
    return json.dumps({"answer": "ok", "references": []})

  _enable_llm(monkeypatch, fake)
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  prompt = seen["prompt"].lower()
  assert "complete list" in prompt
  assert "every section relevant" in prompt


def test_retrieve_returns_trace_and_follow_ups(monkeypatch):
  """Trace has read_structure + read_pages from cited nodes; 2-3 follow-ups."""
  def fake(model, prompt):
    return json.dumps(
        {
            "answer": "Refunds within 30 days. [[cite:n2]]",
            "references": [{"doc_id": "d1", "node_id": "n2"}],
            "follow_ups": [
                "How do I start a refund?",
                "Are shipping fees refundable?",
            ],
        }
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve",
      json={"query": "what is the refund policy?", "trees": [_TREE_D1]},
  )
  assert resp.status_code == 200
  body = resp.json()
  # answer + references unchanged by the new fields.
  assert "[[cite:n2]]" in body["answer"]
  assert [r["node_id"] for r in body["references"]] == ["n2"]
  # Follow-ups pass through (2-3 grounded questions).
  assert body["follow_ups"] == [
      "How do I start a refund?",
      "Are shipping fees refundable?",
  ]
  # Trace: structure read for the doc, then the cited node's pages (3-5).
  assert [s["type"] for s in body["trace"]] == ["read_structure", "read_pages"]
  assert "'d1'" in body["trace"][0]["label"]
  assert body["trace"][1]["label"] == "Read pages 3, 4, 5 from 'd1'"


def test_retrieve_follow_ups_capped_and_malformed_degrades(monkeypatch):
  """Over-long follow-up lists cap at 3; a non-list field degrades to []."""
  def capped(model, prompt):
    return json.dumps(
        {"answer": "ok", "references": [], "follow_ups": ["a", "b", "c", "d"]}
    )

  _enable_llm(monkeypatch, capped)
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.json()["follow_ups"] == ["a", "b", "c"]

  def malformed(model, prompt):
    return json.dumps(
        {"answer": "ok", "references": [], "follow_ups": "not a list"}
    )

  _enable_llm(monkeypatch, malformed)
  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.json()["follow_ups"] == []


def test_retrieve_trace_groups_by_document(monkeypatch):
  """Trace groups per consulted doc; read_pages derives from that doc's refs."""
  def fake(model, prompt):
    if "document router" in prompt:
      return json.dumps({"doc_ids": ["d1", "d2"]})
    return json.dumps(
        {
            "answer": "a",
            "references": [
                {"doc_id": "d1", "node_id": "n2"},
                {"doc_id": "d2", "node_id": "m1"},
            ],
            "follow_ups": ["next?"],
        }
    )

  _enable_llm(monkeypatch, fake)
  resp = client.post(
      "/retrieve",
      json={"query": "q", "trees": [_TREE_D1, _TREE_D2]},
  )
  assert resp.status_code == 200
  trace = resp.json()["trace"]
  labels = [s["label"] for s in trace]
  assert "Read the document structure of 'd1'" in labels
  assert "Read pages 3, 4, 5 from 'd1'" in labels
  assert "Read the document structure of 'd2'" in labels
  assert "Read pages 1, 2, 3, 4 from 'd2'" in labels


def test_retrieve_rejects_empty_query():
  resp = client.post(
      "/retrieve",
      json={"query": "", "trees": [{"doc_id": "d1", "nodes": []}]},
  )
  assert resp.status_code == 422


def test_retrieve_requires_a_tree():
  resp = client.post("/retrieve", json={"query": "q", "trees": []})
  assert resp.status_code == 422


# --- Async retrieve hardening: async path, timeout, concurrency limiter. ---

import asyncio
import inspect

from fastapi import HTTPException

from app.models import RetrieveRequest, RetrieveResponse


def test_retrieve_endpoint_and_client_are_async():
  """The retrieve path is async so OpenAI waits park on the event loop."""
  assert inspect.iscoroutinefunction(main.retrieve)
  assert inspect.iscoroutinefunction(pageindex_client.PageIndexClient.retrieve)


def test_retrieve_awaits_async_acompletion(monkeypatch):
  """retrieve drives litellm's async acompletion (a coroutine), not a sync call."""
  seen = {}

  async def acompletion(model, messages, **kwargs):
    seen["timeout"] = kwargs.get("timeout")
    seen["num_retries"] = kwargs.get("num_retries")
    return _llm_response(json.dumps({"answer": "ok", "references": []}))

  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(pageindex_client, "acompletion", acompletion)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")

  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  # Per-request timeout + bounded retries are threaded into the LLM call.
  assert seen["timeout"] == main._client._settings.llm_timeout_sec
  assert seen["num_retries"] == main._client._settings.llm_max_retries


def test_llm_timeout_default_is_generous_for_reasoning_model():
  """Default is 120s: the answer step's reasoning model routinely takes 30-90s,
  so a shorter bound would 504 real answers."""
  from app.config import Settings

  assert Settings().llm_timeout_sec == 120


def test_retrieve_slow_but_under_budget_completes(monkeypatch):
  """A completion slower than a threshold but under the timeout budget (e.g. a
  30-90s reasoning answer) succeeds rather than being killed."""
  async def slow_success(model, messages, **kwargs):
    await asyncio.sleep(0.1)  # Well under the 1.0s budget below.
    return _llm_response(json.dumps({"answer": "grounded", "references": []}))

  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(pageindex_client, "acompletion", slow_success)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")
  monkeypatch.setattr(main._client._settings, "llm_timeout_sec", 1.0)

  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 200
  assert resp.json()["answer"] == "grounded"


def test_retrieve_enforces_llm_timeout(monkeypatch):
  """A completion slower than the timeout fails with a typed 504, never hangs."""
  async def slow(model, messages, **kwargs):
    await asyncio.sleep(5)  # wait_for cancels this well before it completes.
    return _llm_response(json.dumps({"answer": "never", "references": []}))

  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(pageindex_client, "acompletion", slow)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")
  monkeypatch.setattr(main._client._settings, "llm_timeout_sec", 0.05)

  resp = client.post("/retrieve", json={"query": "q", "trees": [_TREE_D1]})
  assert resp.status_code == 504


def test_retrieve_semaphore_bounds_concurrency(monkeypatch):
  """The semaphore caps concurrent in-flight LLM calls under a burst."""
  monkeypatch.setattr(main._client._settings, "retrieve_max_concurrency", 2)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)

  state = {"in_flight": 0, "peak": 0}

  async def tracking(model, messages, **kwargs):
    state["in_flight"] += 1
    state["peak"] = max(state["peak"], state["in_flight"])
    await asyncio.sleep(0.02)  # hold the slot so a burst overlaps.
    state["in_flight"] -= 1
    return _llm_response(json.dumps({"answer": "ok", "references": []}))

  monkeypatch.setattr(pageindex_client, "acompletion", tracking)

  async def burst():
    # The client's semaphore binds lazily to this loop with the patched cap.
    engine = main._client
    req = RetrieveRequest(query="q", trees=[_TREE_D1])
    await asyncio.gather(*(engine.retrieve(req) for _ in range(10)))

  asyncio.run(burst())
  assert state["peak"] <= 2
  assert state["peak"] >= 1


def test_retrieve_at_capacity_returns_503(monkeypatch):
  """When no slot frees within the timeout, retrieve fast-fails 503, not hangs."""
  monkeypatch.setattr(main._client._settings, "retrieve_max_concurrency", 1)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")
  monkeypatch.setattr(main._client._settings, "llm_timeout_sec", 0.05)
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)

  async def slow(model, messages, **kwargs):
    await asyncio.sleep(1)  # holds the only slot past every waiter's budget.
    return _llm_response(json.dumps({"answer": "ok", "references": []}))

  monkeypatch.setattr(pageindex_client, "acompletion", slow)

  async def burst():
    engine = main._client
    req = RetrieveRequest(query="q", trees=[_TREE_D1])
    return await asyncio.gather(
        *(engine.retrieve(req) for _ in range(3)), return_exceptions=True
    )

  results = asyncio.run(burst())
  codes = [r.status_code for r in results if isinstance(r, HTTPException)]
  # At least one waiter is turned away with a typed 503 rather than queueing.
  assert 503 in codes


# --- Resilience under saturation (liveness/readiness, load shedding). --------


def test_health_is_async_and_trivial():
  """Liveness handler must be async so a busy loop can't delay it."""
  assert inspect.iscoroutinefunction(main.health)


def test_ready_ok_when_configured_and_unsaturated(monkeypatch):
  """Readiness reports 200 when configured and a retrieve slot is free."""
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")
  main._client._sem = None  # not saturated
  resp = client.get("/ready")
  assert resp.status_code == 200
  assert resp.json()["status"] == "ready"


def test_ready_503_when_unconfigured(monkeypatch):
  """A misconfigured node reports not-ready (503 + Retry-After), not alive-only."""
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "")
  resp = client.get("/ready")
  assert resp.status_code == 503
  assert resp.headers.get("Retry-After") == "1"


def test_saturation_sheds_load_and_keeps_health_fast(monkeypatch):
  """Under a saturating burst: /health stays fast, no crash, excess sheds 503."""
  monkeypatch.setattr(main._client._settings, "retrieve_max_concurrency", 2)
  monkeypatch.setattr(main._client._settings, "openai_api_key", "sk-test")
  monkeypatch.setattr(main._client._settings, "llm_timeout_sec", 0.1)
  monkeypatch.setattr(pageindex_client, "PAGEINDEX_AVAILABLE", True)

  async def slow(model, messages, **kwargs):
    await asyncio.sleep(0.08)  # holds a slot long enough to saturate the cap.
    return _llm_response(json.dumps({"answer": "ok", "references": []}))

  monkeypatch.setattr(pageindex_client, "acompletion", slow)

  async def scenario():
    req = RetrieveRequest(query="q", trees=[_TREE_D1])
    burst = [
        asyncio.create_task(main._client.retrieve(req)) for _ in range(20)
    ]
    await asyncio.sleep(0.02)  # let the burst saturate the limiter.
    # Liveness must answer instantly even while the loop is saturated.
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    health = await main.health()
    elapsed = loop.time() - t0
    results = await asyncio.gather(*burst, return_exceptions=True)
    return health, elapsed, results

  health, elapsed, results = asyncio.run(scenario())
  # Liveness answered promptly and correctly despite saturation.
  assert health.status == "ok"
  assert elapsed < 0.05
  # Every request resolved (no hang) into a typed result - no unexpected crash.
  assert len(results) == 20
  assert all(isinstance(r, (RetrieveResponse, HTTPException)) for r in results)
  # Excess load is shed with a clean 503, not queued unboundedly.
  codes = [r.status_code for r in results if isinstance(r, HTTPException)]
  assert 503 in codes
  # And some requests still completed successfully (graceful, not total failure).
  assert any(isinstance(r, RetrieveResponse) for r in results)
