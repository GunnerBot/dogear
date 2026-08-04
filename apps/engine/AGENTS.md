# Project agent memory

This file is the project's committed home for project-intrinsic agent knowledge: build, test, release, architecture, and sharp-edge notes that should travel with the code.

- Add durable project-specific notes here as they are discovered through real work.

## Architecture

Stateless FastAPI service. No DB, no tenant knowledge - it acts only on explicit request inputs.
`app/config.py` (env settings) -> `app/models.py` (typed contract) -> `app/pageindex_client.py` (the single seam over PageIndex) -> `app/main.py` (endpoints).

## PageIndex OSS

VectifyAI/PageIndex (MIT) has **no PyPI package and no setup.py/pyproject** - it is a clone-and-run repo.
It is vendored by cloning to `/opt/pageindex` and put on `PYTHONPATH` (see Dockerfile); its own deps come from its `requirements.txt`.
The package imports fine only when its runtime deps (litellm, pymupdf, PyPDF2, pyyaml, python-dotenv) are installed.
`app/pageindex_client.py` guards the import so the service still boots without it (`/health` reports `pageindex_available: false`).

### `page_index_main` contract (the seam `/index` uses)

`pageindex.page_index_main(doc, opt)` takes `doc` as a `.pdf` file-path string OR a `BytesIO`, and returns `{"doc_name": ..., "structure": [node, ...]}` (plus `"doc_description"` only when `if_add_doc_description: yes`).
Each node dict is `{title, node_id, start_index, end_index, nodes[]}` with an optional `summary`; `start_index`/`end_index` are 1-based int page numbers.
This shape lines up 1:1 with `TreeNode`, so `_to_tree_node` is a direct field copy plus recursion over `nodes`.

**`_build_opt` pins every option the service depends on**, including ones that currently match PageIndex's own `config.yaml`.
Anything left unpinned is decided by the library's defaults, so a version bump would silently change the shape of every tree.
Pinned: `if_add_node_id: yes` (references cite node_id), `if_add_node_summary: no`, `if_add_node_text: no`, `if_add_doc_description: no`, plus the model and the three size knobs.
`_to_tree_node` therefore copies only `node_id`, `title`, `start_index`, `end_index` and `nodes` - not `summary`, not `text`.

**Node summaries and node text are both deliberately off.**
Summaries were audited against 171 real ground-truthed cases: the needle was absent from its document's tree in 75.4% of them, and 0% of lot numbers, item codes, person names, filename-only strings or quantity discrepancies appeared in *any* summary - a summary paraphrases away exactly the tokens retrieval needs, at one LLM call per node (1,165 calls over a real customer's 32-document corpus, 1,001 of them on one document).
Node text was a third copy of bytes the caller already stores twice, persisted into the tree and re-sent to `/retrieve` on every chat turn, unread by anything.
The words live in `IndexResponse.pages`, which is what the caller's lexical index is built from; that is the one copy retrieval actually uses.
`TreeNode.summary` survives as a field only so trees indexed before this still round-trip and keep their summary - nothing generates a new one.

**`if_add_doc_description` cannot be used** even though the router now runs on descriptions.
The library only honours that flag inside its `if_add_node_summary == "yes"` branch, builds the description out of those summaries, and never reaches it for a document that skips hierarchy inference.
`PageIndexClient._describe` generates the description instead (see below).

### `/index` input formats and ingestion

`/index` accepts three source shapes (exactly one): `pdf_base64`/`pdf_path` (a PDF, text or scanned) and `docx_base64` (a Word doc); `s3_key` stays 501.
The viewer is PDF.js, so `app/convert.py` normalizes every source to a **text-bearing PDF** before PageIndex sees it:
Word -> PDF via LibreOffice headless (`libreoffice`/`soffice`, isolated `-env:UserInstallation` profile per call so concurrent conversions don't lock); unreadable *pages* -> `ocrmypdf --skip-text --pages` (Tesseract); everything else untouched.
`convert.py` shells out to the CLIs only (no new Python dep), so the service still imports/runs without any of them; the tools are needed only when the Word/OCR path is actually hit.

`/index` now returns **`IndexResponse`** (a `DocumentTree` subclass) carrying `viewable_pdf_base64`: the produced PDF the tree's page numbers refer to, set **only** when a new artifact was made (Word conversion or OCR) and `null` otherwise (caller already holds the original).
`IndexResponse` also carries **`pages: list[PageText]`** (`{page_no, text, source}`, 1-based) - the indexed PDF's text page by page, which is what the caller's vectorless lexical index is built from.
`DocumentTree` itself stays a pure tree because `/retrieve` takes it back as input - the only fields added to it are `title` (the filename) and `description` (one sentence), both of which retrieval *routes on*; don't add payload fields to it.

Page text comes from `convert.pdf_page_texts`, which runs `pdftotext - -` once and splits on the form feed poppler writes between pages (dropping the trailing empty element), so the list index maps straight onto a 1-based page number.
`PageIndexClient._ingest` owns the whole ingest - convert, extract, classify, OCR, re-extract - because page text *is* the OCR detector, so splitting extraction from the OCR decision would mean extracting twice or deciding blind.
It always extracts from the bytes actually handed to PageIndex (post-LibreOffice, post-OCR), which is what makes `page_no` line up with tree page ranges and with `viewable_pdf_base64`; extracting from the original upload instead would silently misalign every OCR/Word document.
It runs inside `_index_sem` like the other subprocess work; missing poppler degrades `pages` to `[]` - and with it all OCR routing, since there is no text to judge and no renderer to probe with - rather than failing the index.

#### Per-page OCR: text is the detector, ink is the tiebreak

A page with no text layer is invisible to every search no matter how good retrieval gets, and **detection used to be document-level**: `pdf_has_text_layer` read the first pages, and one text page anywhere made the whole file "text", so a mostly-text PDF with three scanned pages in the middle indexed those pages blank and silent.
Even had it fired, `ocrmypdf --skip-text` would have skipped every page that had any text, so the trigger *and* the mode were both wrong.
That function is gone; `convert.classify_pages` replaces it and returns one verdict per page.

**The rule: a page whose extracted text is under 16 stripped chars is unreadable unless the rendered page is also empty, in which case it is genuinely blank.**
Measured over a real customer's 34-document, 151-page corpus:

- **Character count alone cannot decide.**
  Text density does not separate the classes: honest form pages run as low as 1.37 chars/in² (`Hiring Process Form`, 19 pages of one data row each) while the one page in the corpus actually hiding content runs 3.69.
  There is no density threshold with a gap in it.
- **`chars < 16` is safe as the *candidate* test.**
  Re-rendering 27 real corpus pages as image-only scans extracted to **0 chars, all 27** - an unreadable page yields nothing, not a little.
  The thinnest page in the corpus that genuinely carries words holds 33.
- **Ink decides blank vs unreadable.**
  `convert.page_ink_fraction` renders the page alone at 50 dpi grayscale (`pdftoppm`) and counts pixels darker than 240.
  The corpus' one genuinely blank page renders **0.000%**; every page carrying content renders **>= 1.45%**; the thinnest real page in the corpus - a single 33-character sentence - still renders **0.169%**.
  `_MIN_INK_FRACTION = 0.0005` sits an order of magnitude below that (~117 dark pixels on a letter page).
- **Zero false positives, zero cost, on the real corpus.**
  150 pages classify `pdftotext`, 1 classifies `blank` (one two-page check-weight form, p2 - genuinely empty, not the scan it was suspected to be), and 0 go to OCR.
  The probe only runs on pages that already failed the text test, so classification over all 34 documents costs **0.12s total**.
- **Unmeasurable ink means needs OCR, never blank.**
  Guessing "blank" for a page that could not be rendered would drop a customer's scanned page silently, which is the failure this exists to remove.

On the true-positive side, real corpus documents had pages replaced by image-only renders of themselves: detection picked exactly the spliced pages (`[2]`, `[1]`, `[3,4,7]`), OCR recovered **90-98%** of each page's original text, and **no readable page's text changed**.
Under the current flags `--pages` is what keeps readable pages out of the run, so the granularity is now load-bearing rather than a wall-clock optimization (see below).

#### The treatment has to agree with the trigger: `--force-ocr`, never `--skip-text`

`ocr_pdf` runs `ocrmypdf --force-ocr --oversample 300 --deskew --rotate-pages --output-type pdf --quiet --pages <list>`, and `pages` is a **required, non-empty** argument - `--force-ocr` rasterizes whatever it is pointed at, so an unrestricted run would flatten every page that reads perfectly well.

It used to run `--skip-text`, which skips "any page that already contains text", while `classify_pages` selects a page at **under 16** characters.
A scan carrying a stray page number, a header fragment, or prior OCR noise was therefore selected by `--pages` and then silently declined: exit 0, page still unreadable, and `_relabel_after_ocr` recorded it `ocr` anyway because its 1-15 characters are non-empty - a provenance lie a future debugger chases.
The original validation missed this because its true-positive pages were pure image renders with **exactly zero** characters, and zero-character pages are not skipped; the 1-15 window was never sampled.
Measured on `tests/data/stray_page_number_scan.pdf` (a 200 dpi scan whose only text is a 6-character page number): `--skip-text` leaves it at **6 characters**, `--force-ocr` yields **243**, and the readable page beside it is byte-identical either way.
That fixture is generated - `tests/data/src/build.sh` prints the scanned page with headless Chrome, rasterises it to a grayscale 200 dpi JPEG, and prints the two-page PDF around it - so the shape it pins can be re-created rather than trusted.
Rasterizing is safe here by construction - the page was judged unreadable, and the at most 15 characters discarded are read back off the raster.
`--force-ocr` has no skip path at all, which is what makes the `ocr` provenance true rather than hopeful.

**The preprocessing flags are measured, not assumed** (12-13 real corpus pages re-rendered as scans, scored per page against that page's own text; identifiers = the 47 lot numbers, form codes and part numbers on those pages):

- **`--oversample 300`** - nothing set an OCR input resolution before, so ocrmypdf rasterized at the page's own image resolution while Tesseract is tuned for ~300 dpi.
  At 150 dpi identifiers go **27/47 -> 41/47** (mean word recall +0.063), at 200 dpi **34/47 -> 42/47**, and at >= 300 dpi it is a no-op.
  The gain concentrates where it matters: a dense small-print form goes **0.018 -> 0.776** word recall at 150 dpi, from lost to searchable.
  It is not free - at 96 dpi identifiers drop 28/47 -> 22/47, and one landscape maintenance log at 200 dpi lost 0.953 -> 0.752 word recall - but sub-100-dpi scans are rare and poor either way, and separating the cases would mean reading per-page image resolution, a new PDF dependency to dodge a loss smaller than the win.
- **`--deskew`** - neutral upright (0.794 -> 0.792, 42/47 either way), decisive at 3 degrees of feeder skew (0.605 -> 0.652, **25/47 -> 37/47**). ~0.5s/page.
- **`--rotate-pages`** - uses the installed `osd` data on a page fed sideways or upside down, where OCR otherwise returns nothing: **0/47 -> 15/47** identifiers at 90 degrees and **0/47 -> 12/47** at 180. No measurable change upright. ~0.5s/page.
- **`--clean` was measured and rejected** - on speckled photocopy-grade scans it moved word F1 by +0.004 (heavy noise) and +0.004 (light noise), inside the noise, for +50% wall clock and `unpaper`, which the image does not ship.
- **`--image-dpi` does not apply** - ocrmypdf honours it only when the input is an image file, and every input here is already a PDF.

**Language is `eng` only, silently.** The image installs `eng` and `osd`, and nothing passes `-l`, so a scanned page in another language comes back as plausible-looking garbage with no error anywhere.
Fixing that means shipping more `tesseract-ocr-*` packages and choosing a language per document, which no field in the request contract carries today.

**`PageText.source` is the per-page provenance** and is always set: `pdftotext` | `ocr` | `ocr_empty` | `blank` | `ocr_unavailable` | `ocr_failed`.
Free string like `Passage.match` - the engine never branches on it, and a new extractor (the api's pypdf-union work) must not become a 422 on an older peer.

**An OCR failure does not fail the index.**
`_mark_ocr_failure` stamps the affected pages `ocr_unavailable` (503 - tool absent or fork failed) or `ocr_failed` (anything else) and logs the doc_id and page list; the typed 503/422/504 only stands when **no** page is readable, mirroring `_structure_or_pages`.
A page that needed OCR and did not get it is never indistinguishable from an ordinary empty page - that silence is the whole defect.

**What OCR is *not* the answer for: a text-bearing page with an embedded figure.**
That same form's p1 is the corpus' only such page (345 chars of text plus a 14%-of-page mold diagram).
Recovering it needs `--redo-ocr`, which rasterizes and re-lays the whole page, and the yield measured out at two useful words (`BACK`, `FRONT`) buried in handwriting noise like `C\O\CV\O ~ NOV OL ONO NON` that would pollute the lexical index.
Not worth it on this evidence; revisit only if a corpus turns up with figure-heavy pages.

### Hierarchy inference is skipped for documents that cannot use it

Measured over a real customer's 34-document corpus: 24 of 32 stored trees have no hierarchy at all (no node has a child), and every document longer than 4 pages came back from PageIndex as one node per page, each with an *identical* title and overlapping page ranges - full TOC inference for nothing.
`_is_repetitive` catches those before any LLM call, from page text alone, and `build_tree` sends them straight to `_page_nodes`.

**The rule: `len(pages) >= 5` and the median word-set Jaccard of consecutive pages `>= 0.85`.**
Chosen on the measured spread: the seven genuine logs score a median of 0.932-1.000 and every document with real structure scores `<= 0.75`, so the threshold sits in that gap.
It fires on exactly those 7 of 34 documents with zero false positives.
The page floor matters: below 5 pages the median is a single noisy sample, and short documents are where inference *earns* its cost - a 2-page CAPA form yields 9 distinct citable sections and a 564-char single-page form yields 6.

There is deliberately **no page-count "short document" skip**, though the decisions doc lists one.
No rule over page text separates the 1-page documents that produce a single node from the 1-page documents that produce 4-6 genuinely distinct sections, and skipping inference on short documents would delete the one benefit the tree is being kept for (71% of cases get a distinct section title).
The measurable saving there is ~3 LLM calls per document. Not worth it.

`RECEIVING LOG - Form Responses 4.pdf` (9 pages, 25k chars per page) is **not** repetitive by this rule (median 0.225 - its pages carry different data) and still costs a failed inference before landing on the same `_page_nodes` floor via `_structure_or_pages`.
Catching it up front needs a page-*density* signal, which no decision asked for; the existing fallback already handles it correctly.

Conversion knobs: `DOGEAR_CONVERT_TIMEOUT_SEC` (Word + detection, default 120) and `DOGEAR_OCR_TIMEOUT_SEC` (default 300) bound wall-clock per external call.

### `/index` failure contract

`build_tree` validates + detects the source first (`_resolve_input`: 422 for bad base64 / non-PDF bytes / missing file; 501 for `s3_key`), **then** the capability gate (503 if PageIndex or `OPENAI_API_KEY` is absent), and only then the expensive ingest (`_ingest`) - so a misconfigured server never spends a LibreOffice/OCR process before failing 503.
Conversion failures are typed: 422 (corrupt/unsupported input or a converter non-zero exit), 503 (the CLI is not installed, or `subprocess.run` could not fork at all - EAGAIN/EMFILE under a concurrent-ingest burst, the one way an external call fails before it starts), 504 (exceeded the time budget).
Those types still apply to the Word conversion; **OCR is the exception** - its failures are recorded per page rather than raised (see the per-page OCR section above).
PageIndex itself is 422 on its `ValueError`, else 502 - but only when there is nothing left to return; see the fallback below.
Every failure is a typed `HTTPException`, never a crash.

**A binary body must never reach FastAPI's default validation-error handler.**
That handler echoes the offending input through `jsonable_encoder`, whose `bytes` encoder is a strict `o.decode()`, so a caller posting a raw PDF or a multipart upload to these JSON endpoints crashed the *handler itself* with `UnicodeDecodeError` and got an unhandled **500**.
`main.validation_error` replaces it and summarizes bytes as `<N bytes>`; do not remove it, and do not let raw request bodies back into an error payload.

**Structure-inference failure degrades, it does not fail the request** (`_structure_or_pages`).
PageIndex's hierarchy inference dead-ends on real documents in at least two distinct ways, both of which surfaced as a 502 that lost the document entirely:
`verify_toc` returns accuracy 0 outright when the last TOC entry's page is in the first half of the document (an 11-page form log whose only heading is on page 1 always trips this), and the no-TOC branch then raises `Exception('Processing failed')`;
and `generate_toc_continue` raises `finish reason: max_output_reached` when a dense export (a 9-page spreadsheet dump, ~227k chars) overruns the model's output budget mid-TOC.
Neither is a bad document, so whenever `pages` is non-empty the index degrades to `_page_nodes` - a flat one-node-per-page tree, `node_id` in PageIndex's own zero-padded scheme, no LLM involved, and the words reachable through `IndexResponse.pages`.
The typed 422/502 only stands when there is no page text to fall back on.
This also means a total OpenAI outage yields flat trees rather than failures; the `logger.warning` naming the doc_id is the signal to watch.

`ValidationError` is a `ValueError`, so the PageIndex→`TreeNode` mapping is deliberately in its own `try`: a node emitted with a null `title` or page index is malformed output (502), not an unreadable PDF (422), and before that split it escaped `build_tree` as an unhandled 500.

Not the engine's to fix: a **wedged `running` job** is api-side. `DbJobQueue.claim_next` commits `status = running` and `claim_next` only ever selects `queued`, while `process_job` catches just `(EngineError, OSError, KeyError, ValueError)` - so any other exception, or the worker dying mid-job, strands the row forever with no reaper.

## LLM via LiteLLM

PageIndex uses LiteLLM, so the provider is a pure config swap.
Default is OpenAI `gpt-5-mini` with `OPENAI_API_KEY`; to switch, set `DOGEAR_MODEL` to another LiteLLM model string (e.g. `gemini/gemini-1.5-pro`) and provide that provider's key.
Keys are never hardcoded; LiteLLM reads them from the environment. Model settings flow through `PageIndexClient._build_opt` into PageIndex's `ConfigLoader().load(...)`, which returns a `SimpleNamespace` (attribute access, not dict).

### `/retrieve` contract

PageIndex OSS has **no** reusable reasoning-retrieval function: `pageindex/retrieve.py` only exposes tool functions (`get_document_structure`, `get_page_content`) with zero LLM logic, and the reasoning lives in an agentic example, not the library.
So `/retrieve` implements the reasoning as prompt glue over the *supplied* trees (it never re-indexes), driving litellm directly.
The supplied nodes carry a title and a page range and nothing else (`if_add_node_summary: no`, `if_add_node_text: no`), so a reference `snippet` is `node.summary or node.title` - the title, except on trees old enough to still carry a summary.
Field-level facts are answerable only from `passages`; the structure exists for *citation*, not for content.

Model split (latency): only the main `_answer` uses the reasoning model `retrieve_model` (`gpt-5-mini`, `DOGEAR_RETRIEVE_MODEL`). The mechanical sub-steps - `_route` and `_follow_ups` - use the fast `retrieve_aux_model` (`gpt-4o-mini`, `DOGEAR_RETRIEVE_AUX_MODEL`), cutting a typical retrieve ~3x. `_build_opt` still passes `retrieve_model` into PageIndex's index config; that is separate and unchanged.

Three LLM steps in `PageIndexClient.retrieve`: `_route` asks the fast model to pick candidate `doc_id`s from a catalog of **one description per document** (skipped for a single tree, and skipped entirely when no supplied tree has a description; any routing failure - LLM error, unparseable output, empty/unknown selection - falls back to searching all trees, never fails the request), then `_answer` (reasoning model) reasons over the selected trees' structure and returns `{answer, references:[{doc_id, node_id}]}`, while `_follow_ups` (fast model) runs **concurrently** with `_answer` via `asyncio.gather` so it adds no wall-clock. `retrieve` attaches the gathered `follow_ups` onto the answer response; `_answer` no longer emits them. Only `_answer` can raise (its typed 502/504/503 propagate through the gather); `_follow_ups` swallows everything and degrades to `[]`.
Each `(doc_id, node_id)` maps back to a real supplied node for its true page range; pairs that do not resolve are dropped, so references always point at genuine tree nodes.
`_answer`'s `answer` is **Markdown** (headings, bold, lists) carrying inline `[[cite:NODE_ID]]` markers.
Inline markers and `references` are **decoupled by design**: inline markers are the sparse, curated few; `references` is the full source set.
Inline `[[cite:...]]` markers are deliberately **sparse** - the prompt tells the model to cite only substantive claims (a specific fact, step, rule, or constraint), at most one marker per claim, and never to re-cite the same source across adjacent claims - a handful of well-placed markers, not one per bullet (the frontend renders these as clickable citation chips).
`references`, by contrast, is the **complete** list of sections relevant to the answer (the model is told to include every relevant section, not only the inline-marked ones) - this powers the frontend Sources strip.
Reconciliation in `_answer` builds `references` as the union of the model's `references` list AND every inline marker's node, validated against the supplied trees via `_CITE_MARKER`: a marker whose node_id resolves to a real node is promoted into `references` (so every inline marker's node_id is guaranteed present there); a marker for an unknown node is stripped from the answer. As a parse-side backstop against an over-eager model, repeated inline markers for an **already-cited** node are also stripped, so a given source appears inline at most once - this trims only the answer text, never `references`. Inline markers carry only node_id (no doc_id), so a `node_id -> (doc_id, node)` map resolves them, first doc winning on a cross-doc collision.
Failure order: empty-content short-circuit (all trees have no nodes **and no passages were supplied** -> deterministic answer, no LLM, no key needed) precedes the capability gate (503 if PageIndex or `OPENAI_API_KEY` is absent); an LLM/parse failure in `_answer` is 502; empty query / no trees are 422 from `RetrieveRequest`.
`GenerationParams` (temperature, max_output_tokens) is accepted but not threaded through `_llm_acomplete`, which fixes temperature=0 and caps nothing - thread them into the `acompletion` call if per-request tuning is ever needed.

### `/retrieve` async hardening (the QPS-critical, network-I/O-bound path)

The retrieve path is I/O-bound on OpenAI (a Scalene profile found ~70% blocked in socket read, <3% Python CPU), so it is **async**: `POST /retrieve` and `PageIndexClient.retrieve`/`_route`/`_answer` are `async def` and drive OpenAI through litellm `acompletion` **directly** (not PageIndex's sync `llm_completion`, which is never used - it retries ten times with no timeout) via the single seam `PageIndexClient._llm_acomplete`.
The sync `litellm.completion` is imported too, used by exactly one caller: `_describe` on the sync `/index` path. A slow socket then parks on the event loop instead of pinning an anyio worker thread, so one process holds many concurrent OpenAI waits. `/index` stays sync (subprocess ingest is a separate, non-QPS path; sync handlers run on the threadpool, off the event loop).
`_llm_acomplete` is the one place the three retrieve hardening controls live: an `asyncio.Semaphore` (per-loop, lazily bound - `_slot_semaphore` rebinds when the running loop changes so TestClient's per-request loop and prod's single loop both work) caps in-flight LLM calls (`DOGEAR_RETRIEVE_MAX_CONCURRENCY`, default 256, generous but present); the slot acquire and the completion are each bounded by `DOGEAR_LLM_TIMEOUT_SEC` (default 120 - high on purpose: the answer step's reasoning model routinely takes 30-90s over a real doc, so this bounds a genuinely stuck call, not a normal slow one; the outer `wait_for` wraps the whole litellm call including retries, so 120s is the total bound regardless of `num_retries`) via `asyncio.wait_for`; litellm's own `num_retries` (`DOGEAR_LLM_MAX_RETRIES`, default 2) retries transient errors with backoff inside that budget. Failure mapping: at-capacity -> **503 + `Retry-After`** (fast-fail, no unbounded queue/OOM), completion timeout -> **504**, other LLM/parse failure -> **502**. `_answer` re-raises `HTTPException` verbatim (so 503/504 reach the client) and only wraps genuine LLM errors as 502; `_route` still swallows everything and falls back to all trees. Content is read as `resp.choices[0].message.content` (litellm ModelResponse), so tests mock `pageindex_client.acompletion` with an async fn returning that shape.
Resilience under saturation: `/health` (liveness) is a trivial `async def` touching no I/O/lock/LLM, so a busy loop never delays it and a merely-busy pod is not killed. `/ready` (readiness, separate) reports 503 + `Retry-After` when unconfigured or saturated (`_client.readiness()` checks PageIndex + key + `semaphore.locked()`) so a load balancer sheds traffic while the node stays alive. `/index` subprocess conversions are capped by a `threading.BoundedSemaphore` (`DOGEAR_INDEX_MAX_CONCURRENCY`, default 4) - thread-based, not asyncio, since `/index` runs on the threadpool - so heavy OCR/LibreOffice can't pin all cores/workers.

`RetrieveResponse` also carries `trace` and `follow_ups` alongside `answer` + `references` (both default to `[]`, so backward-compatible).
`trace` is a **reconstruction**, not a live capture: PageIndex OSS exposes no tree-search visit log (`retrieve.py` is only tool functions), so `_build_trace` rebuilds it honestly from what the answer step actually used - one `read_structure` step per consulted (selected) doc, plus a `read_pages` step whose page list is the union of the cited nodes' `page_start..page_end` ranges, grouped by doc. `TraceStep` is `{type, label, detail?}` with `type` a free string (`read_structure`/`read_pages`/`thought`) so new step kinds need no model change. Trace labels use `doc_id` (they predate `DocumentTree.title`; switching them to the filename when present would be a UI improvement, not a contract change).
`follow_ups` (2-3 grounded questions) are generated by `_follow_ups` in a **separate fast-model call** (`_FOLLOWUP_PROMPT`, returning `{"follow_ups": [...]}`) run **concurrently** with the answer via `asyncio.gather`, so it uses the fast model without adding a roundtrip - the aux call finishes well before the slow answer. Both degrade gracefully: any `_follow_ups` failure (LLM error/at-capacity/timeout/unparseable/malformed field) or a trace-build error yields `[]` and never breaks the answer (trace build is wrapped defensively even though it is deterministic).
`_follow_ups` keeps being fed `_render_sections`, deliberately: feeding it the answer text instead would be a smaller prompt but would force it to run *after* the answer, trading a 1-2s serial roundtrip on the UI path for bytes that summary removal already made cheap.
Concurrency is worth more than the remaining bytes here.

### Hybrid retrieval: filenames + lexical passages (still vectorless)

The thesis constraint is **vectorless** - no embeddings, no vector store, no ANN index - so the engine closes the "rare literal string" gap without one, by splitting the work: the api owns the lexical index (Postgres FTS + `pg_trgm`, built from `IndexResponse.pages`), the engine stays stateless and consumes its hits.
Do not overfit any of this to form codes; a form code is one instance of an arbitrary niche string.

`DocumentTree.title` (the filename) is rendered by `_doc_label` as `[doc <id>][file "<name>"]` in `_render_sections`, and as a `filename:` header line in `_render_catalog`.
This exists because a rare identifier very often appears **only** in the filename, and before this the LLM saw nothing but a bare UUID per document - making such a query structurally unanswerable.
The `[doc <id>]` prefix is kept intact so existing prompt assertions still hold.

### The router routes on descriptions, one line per document

`_render_catalog` emits `doc_id` + `filename` + `description` per document - **not** a line per node.
Measured over a real customer's 32-document corpus, the node catalog was **172,831 tokens per question**, which exceeds the router model's context window: that call was failing on every question and silently falling back to "search everything".
One description per document is **2,681 tokens**. Removing summaries (which were 87.5% of that catalog) made the node form untenable anyway.

`_describe` generates the description at index time from the first `_DESCRIPTION_CHAR_BUDGET` (4k) chars of page text, on the fast aux model - the same model that consumes it - and degrades to `None` on any failure rather than failing an index over one sentence.
It is generated here and not by PageIndex's `if_add_doc_description`, for the reasons under `page_index_main` above.

**Already-indexed documents keep working and are never lost.**
A tree stored before this change has summaries and no `description`.
Those documents are **omitted from the router catalog entirely** (zero prompt bytes) and **unconditionally added to the selected set** in `_route`: there is nothing to route them on, and a document that cannot be routed must be searched rather than guessed away.
Their stored summaries still render in `_node_line` and still serve as reference snippets, so nothing degrades.
With an all-legacy corpus the router is skipped outright - no LLM call for a catalog that would say nothing - which is honestly what happens today, minus the 172k-token failing call.
Each document self-heals the first time it is re-indexed. No migration, no backfill, no new mechanism.

`RetrieveRequest.passages` is `list[Passage]` = `{doc_id, page_no, node_id?, text, match}` (`match` is a free `str`, not an enum: the engine never branches on it, so a new caller-side match kind must not become a 422).
Two effects, both in `retrieve`:
1. **Lexical override** - `_force_include` adds every passage's `doc_id` back into the selected set after `_route`, in original tree order. The router reasons over one description per document and so routinely drops the very doc whose body holds the literal; a passage is proof and proof outranks a guess. No passages -> exact no-op.
2. **Grounding** - `_render_passages` renders labelled verbatim blocks (`[doc ...][file ...] page N` + text) that `_PASSAGE_BLOCK` puts **ahead of** the structural section lines in `_ANSWER_PROMPT`. The section lines carry only title + page range, so no field-level fact is answerable from them alone.

`_PASSAGE_BLOCK` is prepended via a `{passages}` placeholder that is `""` when no passages arrive, so a passage-free request produces byte-identical prompt text to before - that is the backward-compatibility guarantee, and the reason not to fold the passage wording into the base prompt.
Passages for a `doc_id` not among the supplied trees are dropped, so the answer can only ever cite real trees.

**`_PASSAGE_CHAR_BUDGET` (60k, mirroring the api's assembly budget) bounds the prompt by dropping whole passages, never by cutting one.**
It used to `text[:remaining]`, which re-truncated text the api had already clipped around its match - so an overflowing request could amputate the needle mid-token, silently, with no error anywhere.
The api owns the clipping; overflow here means the caller exceeded its own budget, which is `logger.warning`-ed and then drops the remaining passages intact.
Never reintroduce a slice of `passage.text` on this path.
Citation reconciliation, marker stripping, and `references` are untouched by all of this: page-level precision comes from the passage `page_no`, while `references` keeps pointing at real `node_id`s.

## Build / test

`pip install -r requirements.txt` then `pytest`.
Tests use FastAPI `TestClient` and need neither PageIndex nor an OpenAI key.
To exercise the PageIndex-available path locally, clone PageIndex and set `PYTHONPATH`.
