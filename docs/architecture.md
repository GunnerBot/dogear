# Architecture

Three services, one seam each, and a hard rule about who is allowed to know what.

- **`apps/api`** owns the data: Postgres, object storage, tenancy, the lexical index, and all retrieval.
- **`apps/engine`** owns the document: PDF normalisation, per-page OCR, structure inference, and the answer call.
It is stateless, has no database, and knows nothing about tenants.
- **`apps/web`** owns the experience: the library, the chat, and the split-view PDF reader that follows a citation to its page.

The engine is deliberately the dumb one.
Every decision that depends on *whose* documents these are stays in the api, because that is the only place tenancy is enforced.

## The two paths

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="img/architecture-ingest-dark.png">
    <img alt="Ingest, once per document and off the request path: an upload goes to the api, which stores the original, inserts the document and enqueues a job; a worker claims the job with SELECT ... FOR UPDATE SKIP LOCKED and POSTs /index to the engine, which normalises to a text-bearing PDF and produces structure inference and per-page text into Postgres, plus the original and viewable PDF into object storage" src="img/architecture-ingest-light.png" width="100%">
  </picture>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="img/architecture-query-dark.png">
    <img alt="Query, every question and no LLM in retrieval: a question goes to the api's lexical search, which reads Postgres and asks whether there is any evidence; no evidence abstains with no engine call and no citations, evidence goes to engine POST /retrieve, then to an answer with [[cite:node]] markers, then to the web UI" src="img/architecture-query-light.png" width="100%">
  </picture>
</p>

<details>
<summary>Diagram source</summary>

```mermaid
flowchart LR
  subgraph ingest["Ingest - once per document, off the request path"]
    U["Upload PDF or .docx"] --> API1["api: store original, insert document, enqueue job"]
    API1 --> Q[("ingestion_job queue")]
    Q -->|"SELECT ... FOR UPDATE SKIP LOCKED"| W["worker"]
    W -->|"POST /index"| E1["engine"]
    E1 --> N["normalise to a text-bearing PDF<br/>docx to PDF, per-page OCR"]
    N --> T["structure inference<br/>titles + page ranges"]
    N --> P["per-page text<br/>one row per page"]
    T --> DB[("Postgres<br/>document_tree + document_page")]
    P --> DB
    N --> S3[("object storage<br/>original + viewable PDF")]
  end

  subgraph query["Query - every question, no LLM in retrieval"]
    Qn["Question"] --> L["api: lexical search<br/>exact literal probe + full-text, ranked by measured rarity"]
    L --> DB
    L --> G{"any evidence?"}
    G -->|"no"| AB["abstain: 'nothing matched'<br/>no engine call, no citations"]
    G -->|"yes"| R["engine POST /retrieve<br/>trees + proven passages"]
    R --> A["answer with [[cite:node]] markers"]
    A --> V["web: answer, source list,<br/>PDF open at the cited page"]
  end
```

</details>

Two things in that diagram are the whole design.

**Retrieval never calls a model.**
The lexical path is deterministic, so it is cheap, testable, and repeatable.
The only model call on a question is the single answer call.

**Zero evidence abstains before the engine is asked.**
If nothing in the user's corpus matched, there is nothing to reason over, and asking a model anyway is how you manufacture a confident wrong answer out of section titles.

## Ingest, in more detail

`POST /documents` stores the original upload, inserts a `document` row at status `indexing`, and enqueues a job.
The upload returns immediately; indexing takes seconds to minutes and must not sit on a request.

The worker claims a job with `SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1` and commits the `running` transition inside the claim.
That is what makes `docker compose up -d --scale worker=4` safe: locked rows are skipped rather than blocked, so no two replicas ever claim the same job.

The engine's `/index` then does four things in order, and the order matters:

1. **Normalise.** A `.docx` becomes a PDF via LibreOffice.
The viewer is PDF.js, so everything downstream must be a PDF the browser can render and highlight.
2. **Extract per page.** `pdftotext` once, split on the form feed poppler writes between pages, so the list index is a 1-based page number.
3. **Classify and OCR, per page.** Page text is the detector; see below.
4. **Infer structure.** PageIndex builds a tree of titles and page ranges.
Repetitive logs skip this entirely, and a failure degrades to one node per page rather than losing the document.

The response carries the tree, the per-page text, and - only when a new artifact was actually produced - the viewable PDF.
The worker persists the tree and the pages, stores the viewable PDF, and flips the document to `ready`.

### Per-page OCR: text is the detector, ink is the tiebreak

Detection used to be per *document*: read the first pages, and one text page anywhere made the whole file "text".
A mostly-text PDF with three scanned pages in the middle indexed those three pages blank, silently.
A page with no text is invisible to every search no matter how good retrieval gets, so that is a data-loss bug, not a quality one.

Each page now gets its own verdict:

| Page | Verdict | Handling |
| --- | --- | --- |
| Yields text | readable | Used as-is. Never rasterized - OCR on a clean text page can only make it worse. |
| No text, but ink on the paper | unreadable | OCR'd with `ocrmypdf --force-ocr --pages`, that page alone. |
| No text and no ink | blank | Correctly empty. Never OCR'd, so a blank second page is not re-OCR'd forever. |
| Ink unmeasurable | unreadable | Treated as needing OCR. Guessing "blank" would drop a real scanned page. |

The thresholds are measured, not guessed.
Re-rendering 27 real pages as image-only scans extracted to **0 characters, all 27** - an unreadable page yields nothing, not a little - while the thinnest page that genuinely carries words holds 33.
Ink then separates blank from unreadable: a genuinely blank page renders 0.000 % dark pixels, every page carrying content renders at least 1.45 %, and a single 33-character sentence still renders 0.169 %.

The treatment has to agree with the trigger.
`--skip-text` skips any page that already has *some* text, so a scan carrying a stray page number was selected by the detector and then silently declined - exit 0, page still unreadable, provenance recorded as `ocr` anyway.
Measured on a 200 dpi scan whose only text is a 6-character page number: `--skip-text` leaves it at 6 characters, `--force-ocr` yields 459.

Every page records which of those happened (`pdftotext`, `ocr`, `ocr_empty`, `blank`, `ocr_unavailable`, `ocr_failed`).
A page that needed OCR and did not get it is never indistinguishable from an ordinary empty page.
That silence was the whole defect.

## Query, in more detail

`POST /chat` is Server-Sent Events, and the shape is stable:

```
{"type":"session","session_id":...}          first, so a new session id reaches the UI immediately
{"type":"trace","step":{...}}                one per document read, then searching, then a thought
{"type":"token","text":"..."}                the answer, streamed
{"type":"done","session_id":...,"message_id":...,"references":[...],"follow_ups":[...]}
{"type":"error","detail":"..."}              on engine failure
```

The trace steps are emitted immediately while the engine call runs concurrently, so the 10-30 second wait shows real work instead of a spinner.
They are honest: we really are about to read and search those documents.

References carry a `match` kind, and that is what the UI badges:

- `lexical` - the literal from the question was found verbatim on **this** page. Provable.
- `filename` - found in the document's filename. Also provable, and often the only place a form code appears.
- `fulltext` - the page ranked well on the question's words. Weaker.
- `context` - a neighbour page, included for reading continuity. **Never** presented as proof.

That last distinction matters more than it looks.
Neighbour pages used to go out badged as proven matches while the answer prompt told the model every excerpt had been located by exact search.
On a twenty-page log whose pages are byte-identical apart from the page number, that is exactly how a model cites the wrong page with total confidence and the UI stamps it proven.

Proof is also scoped to the **cited page**, not the enclosing section.
Taking the strongest proof anywhere in a node's page range badged a claim drawn from page 9 as proven because page 7 matched.
A reference spanning several pages cannot say which page the claim came from, so it is structural by construction.

## Tenancy

There is no identity provider yet.
The api resolves a business and a user from `X-Business-Id` / `X-User-Id` behind an `IdentityProvider` protocol; a real IdP swaps in by implementing it.

The invariant it guards is the one that would matter most in production: **every database read is scoped by business id**, and documents are additionally scoped to the uploading user.
It lives in one file (`apps/api/app/repository.py`) and is covered by its own test file, because "we remembered the where clause everywhere" is not a design.

One consequence worth naming: `search_passages` re-resolves its own document scope rather than trusting the ids it was handed.
The filename probe reads evidence straight off the document row, so a caller passing another tenant's document id would otherwise leak the filename.
A test caught that, not a review.

## Why these three services and not one

The engine is the part that is expensive, slow, and stateless.
Indexing a document is a burst of subprocess work (LibreOffice, Tesseract, poppler) and many model calls; answering is a single network-bound call that parks on the event loop.
Splitting it out means the ingest burst cannot starve the chat path, the two scale on different axes, and neither can reach the database.

The api is the part that must be correct about ownership.
Keeping every query in it, and giving the engine no database at all, means a tenancy bug has exactly one place to live.

## Where to look in the code

| Concern | File |
| --- | --- |
| Lexical search decisions | `apps/api/app/search.py` |
| The SQL those decisions run | `apps/api/app/repository.py` |
| Chat SSE and abstention | `apps/api/app/routers/chat.py` |
| Ingestion worker and queue | `apps/api/app/worker.py`, `apps/api/app/queue.py` |
| PDF normalisation and OCR routing | `apps/engine/app/convert.py` |
| Structure, routing, the answer call | `apps/engine/app/pageindex_client.py` |
| Citation chips and PDF highlight | `apps/web/src/routes/AnswerMarkdown.tsx`, `apps/web/src/components/pdfHighlight.ts` |

Each app also carries an `AGENTS.md` with the sharp edges in far more detail than this file, including the defects that produced each rule.
