# dogear-engine

Internal, stateless, **vectorless** retrieval engine.
It wraps [PageIndex OSS](https://github.com/VectifyAI/PageIndex) (MIT) for hierarchical document trees and reasoning tree-search, with [OpenAI](https://platform.openai.com/) (`gpt-5-mini` by default) as the LLM via LiteLLM.

The engine is stateless: it has no database and no tenant knowledge.
It acts only on the explicit inputs of each request.

## Status: Phase 0

Runnable skeleton with typed endpoints and PageIndex + OpenAI wired.
Endpoints return empty-but-typed shapes; real indexing and retrieval land in later phases.

## Endpoints

| Method | Path        | Purpose                                             |
| ------ | ----------- | --------------------------------------------------- |
| GET    | `/health`   | Liveness. Async and trivially fast (no I/O/LLM), so a busy pod is never killed. Reports model and whether a key/PageIndex are present. |
| GET    | `/ready`    | Readiness. 200 when configured and a retrieve slot is free; 503 + `Retry-After` when unconfigured or saturated, so a load balancer sheds traffic without killing the pod. |
| POST   | `/index`    | Build a PageIndex tree for one document (PDF, scanned PDF, or Word). Returns `IndexResponse`. Sync (runs on the threadpool); concurrent conversions are capped so heavy OCR/LibreOffice work can't starve the async path. |
| POST   | `/retrieve` | Answer a query over supplied trees. Async: drives OpenAI via litellm `acompletion`, so one process holds many concurrent waits on the event loop (the path is network-I/O-bound). Returns `{answer, references[]}`. |

Interactive schema: `http://localhost:8000/docs`.

## Input formats and ingestion

The viewer is PDF.js, so every source is normalized to a **text-bearing PDF**
before PageIndex indexes it - that way the viewer can display it and citations
highlight the right span. `/index` picks the path from the source and its
content:

| Source | Detected as | Handling |
| ------ | ----------- | -------- |
| `pdf_base64` / `pdf_path` | PDF | Text extracted page by page; any page whose words are missing is OCR'd on its own (see below). |
| `docx_base64` | Word (.docx) | Converted to PDF with LibreOffice headless, then treated as a PDF. |

Provide **exactly one** source.

**Detection is per page, not per document.** A page whose text is missing is
invisible to every search no matter how good retrieval gets, and the common case
is not a wholly scanned file - it is a mostly-text PDF with a few scanned or
image-only pages in the middle, which a document-level test reads as "has text"
and indexes with those pages blank. Each page is classified from its own
extracted text plus, when that text is missing, a low-resolution render of the
page:

| Page | Verdict | Handling |
| ---- | ------- | -------- |
| Yields text | readable | Used as-is. Never rasterized - OCR'ing a clean text page can only make it worse. |
| No text, but marks on the paper | unreadable | OCR'd with `ocrmypdf --pages` (Tesseract), that page alone. |
| No text and nothing on the paper | blank | Correctly empty. Never OCR'd - otherwise the blank second page of a two-page form is re-OCR'd on every reindex, forever, for nothing. |

Every page in `pages` carries a `source` recording which of those happened
(`pdftotext`, `ocr`, `ocr_empty`, `blank`, `ocr_unavailable`, `ocr_failed`), so
a page that came back empty is diagnosable and a corpus can be re-processed
deliberately. If OCR is unavailable or fails, the affected pages say so rather
than being indexed as ordinary empty pages, and the rest of the document still
indexes; the typed error only stands when no page is readable at all.

`IndexResponse` is the `DocumentTree` plus `viewable_pdf_base64`: the produced
text-bearing PDF the tree's page numbers refer to. It is populated only for the
Word and OCR paths (where a new artifact was made) and is `null` for a text-PDF
passthrough, where the caller already holds the original file. Store this PDF as
the viewable file so the viewer and citation highlighting align with the indexed
pages.

`IndexResponse` also carries `pages`: that same PDF's text, one
`{page_no, text, source}` entry per page in page order, extracted mechanically
with `pdftotext` and Tesseract (no LLM call on this path). Page numbers
therefore line up exactly with the tree's `start_index`/`end_index` and with the
viewable PDF, so the caller can build its own lexical index over the real words
and map a hit back to a page the viewer can open.

Some documents have no hierarchy to infer - a repetitive form log, a spreadsheet
export - and PageIndex's structure step fails on them outright. Rather than lose
the document from every downstream search, `/index` then returns a flat
one-node-per-page tree built from `pages` (no LLM, page-exact citations; the
words ride in `pages`, not on the nodes). The typed 422/502 is reserved for the
case where there is no page text to fall back on either.
Missing poppler degrades `pages` to `[]` - and with it the per-page OCR routing,
since the extracted text is the detector - rather than failing the index.

Pass the original filename as `title` and it is echoed back on the response; it
matters at retrieval time, where a rare identifier often appears only there.

Corrupt or unsupported input, and conversions that exceed their time budget,
surface as typed HTTP errors (422 / 503 / 504), never a crash. The Word and OCR
tools are needed only when those paths are hit; if they are missing the service
still runs and text-PDF indexing is unaffected.

## Hybrid retrieval (vectorless)

Structure alone cannot answer a question about a rare literal string: a form
code, a part number, a serial. It appears in the body text or the filename, and
the tree holds only titles and LLM summaries. The engine stays vectorless - no
embeddings, no vector store, no ANN index - and closes that gap by letting the
caller do the lexical half:

- Each `DocumentTree` may carry its `title`, which is rendered in both the router
  catalog and the answer prompt, so a literal that lives only in a filename is
  matchable.
- `/retrieve` accepts `passages`: `{doc_id, page_no, node_id?, text, match}` hits
  the caller's own lexical search (Postgres full-text + `pg_trgm`) already
  proved. Their `doc_id`s are force-included in the searched set - the router can
  never drop a document the caller proved contains the string - and their
  verbatim text leads the answer prompt, ahead of the structural section lines,
  so the answer is grounded in the real words rather than a summary.

Passage text is capped at 60k characters, so a caller that ignores its own
budget still cannot blow up the prompt. Omit `passages` and `title` and
retrieval behaves exactly as it did before.

## Configuration

All configuration is via environment variables (or a local `.env`, see `.env.example`).
No secret is hardcoded.

| Variable | Default | Meaning |
| -------- | ------- | ------- |
| `OPENAI_API_KEY` | *(empty)* | OpenAI credential. Read directly by LiteLLM. |
| `DOGEAR_MODEL` | `gpt-5-mini` | LiteLLM model string. Any LiteLLM-supported model works. |
| `DOGEAR_RETRIEVE_MODEL` | `gpt-5-mini` | Reasoning model for the main `/retrieve` answer - the one sub-step that needs it. |
| `DOGEAR_RETRIEVE_AUX_MODEL` | `gpt-4o-mini` | Fast model for the mechanical `/retrieve` sub-steps (document routing + follow-up questions). Splitting these off the reasoning model cuts a typical retrieve ~3x (one slow answer call instead of three); the answer + follow-up calls run concurrently, so the aux call adds no wall-clock. |
| `DOGEAR_TOC_CHECK_PAGE_NUM` | `20` | PageIndex: pages scanned for a table of contents. |
| `DOGEAR_MAX_PAGE_NUM_EACH_NODE` | `10` | PageIndex: max pages per tree node. |
| `DOGEAR_MAX_TOKEN_NUM_EACH_NODE` | `20000` | PageIndex: max tokens per tree node. |
| `DOGEAR_LLM_TIMEOUT_SEC` | `120` | Total timeout (seconds) for each retrieve LLM call (retries included) and the wait for a concurrency slot; a stuck completion can't pin a worker (times out 504). High on purpose: the answer step's reasoning model routinely takes 30-90s over a real document, so this bounds a genuinely stuck call, not a normal slow one. |
| `DOGEAR_LLM_MAX_RETRIES` | `2` | Retry cap (with backoff, via litellm) for transient retrieve LLM errors, inside the timeout budget. |
| `DOGEAR_RETRIEVE_MAX_CONCURRENCY` | `256` | Max in-flight retrieve LLM calls. Generous (the path is I/O-bound) but bounded: a burst past it fast-fails 503 + `Retry-After` instead of unbounded-queueing. |
| `DOGEAR_INDEX_MAX_CONCURRENCY` | `4` | Max concurrent `/index` subprocess conversions (LibreOffice/OCR/pdftotext), so heavy ingest can't pin all cores/threadpool workers. |
| `DOGEAR_CONVERT_TIMEOUT_SEC` | `120` | Wall-clock ceiling for Word conversion + text-layer detection. |
| `DOGEAR_OCR_TIMEOUT_SEC` | `300` | Wall-clock ceiling for scanned-PDF OCR. |

Switching LLM providers is a config swap only: set `DOGEAR_MODEL` to another LiteLLM
model string (e.g. `gemini/gemini-1.5-pro`) and provide that provider's key. See
<https://docs.litellm.ai/docs/providers>.

## Run

### Docker (recommended)

PageIndex OSS has no PyPI package, so the image clones it and puts it on `PYTHONPATH`.

```bash
docker build -t dogear-engine .
docker run --rm -p 8000:8000 \
  -e OPENAI_API_KEY="$OPENAI_API_KEY" \
  -e DOGEAR_MODEL=gpt-5-mini \
  dogear-engine
curl localhost:8000/health
```

### Local

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Make PageIndex importable (no PyPI package):
git clone https://github.com/VectifyAI/PageIndex.git /opt/pageindex
pip install -r /opt/pageindex/requirements.txt
export PYTHONPATH=/opt/pageindex

cp .env.example .env   # then edit OPENAI_API_KEY
uvicorn app.main:app --reload
```

Without PageIndex on the path the service still starts; `/health` reports
`"pageindex_available": false` and indexing is disabled.

## Test

```bash
pip install -r requirements.txt
pytest
```

The tests exercise the endpoint contracts and input validation; they do not
require PageIndex or an OpenAI key.
