# dogear-api

Product backend for dogear - a customer-facing, vectorless document-QA service.
FastAPI + Postgres + SQLAlchemy 2.x + Alembic.

This is **Phase 0**: a runnable skeleton with the data model and API contract
frozen. Endpoints are typed stubs (empty lists or `501`); real ingestion and QA
logic land in later tasks.

## Run the demo locally (end-to-end)

Brings up the whole stack - Postgres, MinIO (with the uploads bucket created),
the dogear-engine, the api, and the ingestion worker - then the web frontend, so
you can upload a PDF and ask questions against it.

Prerequisites: Docker, Node 18+, and the sibling repos `../dogear-engine` and
`../dogear-web` checked out next to this one (the compose file builds the engine
from `../dogear-engine`).

1. **Export your OpenAI key** (the engine needs it for real indexing/answers;
   the services boot without it):

   ```sh
   export OPENAI_API_KEY=sk-...
   # Model split (both optional): indexing runs many calls per PDF, so it
   # defaults to the faster/cheaper gpt-4o-mini; answers stay on gpt-5-mini.
   # export DOGEAR_MODEL=gpt-4o-mini            # indexing
   # export DOGEAR_RETRIEVE_MODEL=gpt-5-mini    # answers
   ```

2. **Start the backend stack** from this directory:

   ```sh
   docker compose up --build
   ```

   This starts postgres, minio + the `dogear-documents` bucket, the engine
   (reachable at `http://engine:8000` inside the network), the api (migrations
   run on start), and the worker. The api waits for the engine to report
   healthy. Verify:

   ```sh
   curl localhost:8000/health          # {"status":"ok"}
   ```

3. **Start the frontend** in a second terminal:

   ```sh
   cd ../dogear-web
   npm install
   npm run dev                         # Vite dev server on http://localhost:5173
   ```

   The frontend defaults its API base URL to `http://localhost:8000`, so no
   config is needed. To point elsewhere, set `VITE_API_BASE_URL`:

   ```sh
   VITE_API_BASE_URL=http://localhost:8000 npm run dev
   ```

4. **Use the app:** open <http://localhost:5173>, upload a PDF (the worker indexes
   it via the engine - status goes `indexing` -> `ready`), ask a question, and
   click a citation to open the source document at the cited page.

The api allows the frontend origin (`http://localhost:5173`) via CORS; override
with `CORS_ORIGINS` (a JSON list) if you serve the frontend elsewhere.

Indexing a large PDF runs for minutes (the engine builds the TOC tree via
multiple LLM calls), so the two engine calls have separate timeouts:
`ENGINE_INDEX_TIMEOUT` (seconds, default 600 - it is a background job) and
`ENGINE_RETRIEVE_TIMEOUT` (default 90 - keeps chat responsive). Both are
env-overridable and set in `docker-compose.yml`.

## Layout

- `app/` - FastAPI app: config, db, identity, models, schemas, repository, routers.
- `alembic/` - Postgres schema migrations.
- `tests/` - health, contract smoke, and the tenancy-isolation invariant.
- `docker-compose.yml` - api + worker + engine + postgres + minio (S3, with bucket init).

## Tenancy

Every request resolves a `business_id` and `user_id` via the `IdentityProvider`
protocol (`app/identity.py`). The Phase 0 provider reads the `X-Business-Id` and
`X-User-Id` request headers; a real IdP swaps in by implementing the protocol.
**Every DB read is scoped by `business_id`** (`app/repository.py`) - the top
invariant, covered by `tests/test_tenant_isolation.py`.

## Run - Docker (full local stack)

```sh
docker compose up --build
```

Brings up the API (migrations run on start) plus the worker, the engine,
Postgres, and MinIO (with the uploads bucket created). Health check:

```sh
curl localhost:8000/health          # {"status":"ok"}
```

The OpenAPI contract is served at `localhost:8000/docs` (and `/openapi.json`) -
that generated spec **is** the frozen v1 contract.

### Scaling ingestion

Ingestion is CPU/LLM-heavy (15-45s/doc) and runs on the worker, off the chat
path. The worker is stateless and the queue claim uses `SELECT ... FOR UPDATE
SKIP LOCKED`, so multiple worker replicas drain the queue in parallel without
ever claiming the same job. Scale them:

```sh
docker compose up -d --scale worker=4
```

Size the DB pool for the fan-out: `DB_POOL_SIZE` (default 5) and
`DB_MAX_OVERFLOW` (default 10) are per process, so keep
`DB_POOL_SIZE * (1 api + N workers)` under Postgres `max_connections` (~100).

Example scoped request (identity headers required):

```sh
curl localhost:8000/documents \
  -H "X-Business-Id: 00000000-0000-0000-0000-000000000001" \
  -H "X-User-Id: 00000000-0000-0000-0000-000000000002"
```

## Run - local dev (bare metal)

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env                 # point DATABASE_URL at a running Postgres
alembic upgrade head                 # apply schema
uvicorn app.main:app --reload        # dev server on :8000
```

Documents indexed before per-page text storage existed carry no `document_page`
rows. Backfill them once (re-extracts text locally from the PDF in object
storage - no re-index, no LLM calls, safe to re-run):

```sh
python -m app.backfill
```

## Test

```sh
pip install -e '.[dev]'
pytest
```

Tests run against in-memory SQLite - no Postgres required.

## Retrieval accuracy harness

`python -m app.eval_harness` scores needle-in-a-haystack retrieval. The
*primary* number comes from a real customer corpus (see "Against a real corpus"
below); the generated fixture corpus is the CI gate and lives in
`tests/eval_corpus.py`, outside the shipped package, because generated fixtures
can only measure failure shapes somebody thought to plant.

Two layers, kept apart:

| Layer | Metric | Needs |
|---|---|---|
| Retrieval (primary) | `recall@k`, `mrr`, `recall@char-budget`, `noise_ratio` | nothing - no LLM, no key, no network |
| Answer correctness (opt-in) | `answer_correct` | a live dogear-engine; skipped cleanly when absent |

**Ranking quality and delivered context are measured apart**, and that split is
the point. The old headline was binary page recall with an unbounded K - "did
the page reach the context at all", where K was whatever the character budget
admitted (mean 24 passages, worst 106). Any such metric can be driven to 100% by
admitting more, which is exactly what had happened, so the noise problem hid
behind a 98.8%. What the report prints now:

| Metric | Measures | Cut at |
|---|---|---|
| `recall@k` | ranking, **before** the page cap and the budget | k = 1, 3, 5, 10, 20 |
| `mrr` | ordering quality; a miss counts zero | - |
| `recall@chars` | **delivered** context, after truncation | 10k, 20k, 40k, 60k characters |
| `passages`, `chars`, `noise_ratio` | what the answer prompt actually carries | - |

Characters, not page count, are the binding constraint: pages in a real corpus
run from ~400 to ~64,000 characters, so ranking five pages well is worth nothing
if one of them is 64k. And 147 of the 171 real cases have exactly one correct
page, so `recall@k` is hit-rate@k there - it is genuinely recall only for the
repetitive logs carrying `acceptable_pages`. The report says so in its own
output.

```sh
pytest tests/test_eval_harness.py              # the fixture gate
python -m app.eval_harness --corpus-dir <pdfs> --cases <evalset.json> \
  --fixture-db <scratch postgres url>          # the real-corpus scorecard
python -m app.eval_harness --corpus-dir ... --cases ... --json
python -m app.eval_harness --corpus-dir ... --cases ... --answers
```

Exit code is 1 on an *undocumented* recall miss. A case carrying a `known_gap`
is a written-down product defect: it still counts as a miss in the score, it
just is not treated as a new regression. There are no known gaps at present.

### Against real Postgres

The default in-memory SQLite substitutes a recall-safe approximation for
`websearch_to_tsquery`, so the full-text probe behaves differently there. Both
dialects OR the question's words (an AND used to make the Postgres probe return
nothing for an ordinary question, a defect that reproduced only in production),
but SQLite's substring fallback still matches more than a lexeme would. To
measure the probe production actually runs, point the corpus at a **scratch**
Postgres (it writes rows):

```sh
docker run -d --rm --name dogear-eval-pg -e POSTGRES_USER=eval \
  -e POSTGRES_PASSWORD=eval -e POSTGRES_DB=eval -p 55432:5432 postgres:16
DATABASE_URL='postgresql+psycopg://eval:eval@localhost:55432/eval' alembic upgrade head
```

Every report ends with a `dialect` line saying which database produced it, and
off Postgres it lists the failure classes that run could not have detected. The
same fixture gate re-runs against Postgres in CI when
`DOGEAR_TEST_DATABASE_URL` points at a scratch database migrated to head:

```sh
DOGEAR_TEST_DATABASE_URL='postgresql+psycopg://eval:eval@localhost:55432/eval' \
  pytest tests/test_eval_harness.py
```

Without it that test skips, and the skip reason names what is going unmeasured.

### Against a real corpus (the primary accuracy number)

A directory of PDFs named exactly as they were uploaded, plus a ground-truthed
evaluation set. Neither lives in this repository - a real corpus carries
customer data - so both are paths.

```sh
python -m app.eval_harness \
  --corpus-dir /path/to/pdfs --cases /path/to/evalset.json \
  --fixture-db 'postgresql+psycopg://eval:eval@localhost:55432/eval'
```

`--extractor union|pypdf|pdftotext` chooses how the PDFs become page text.
`union` is the default because it is what `app/backfill.py` stores; the
single-extractor entries stay as comparisons, because "which extractor lost this
needle" has to be answerable. The case schema is documented in
`app/eval_corpus_real.py`; the three fields the generated corpus has no
equivalent for are `acceptable_documents` (a byte-identical re-upload - either
copy is a correct answer), `acceptable_pages` (a form log whose pages are all
identical, where a single-page truth is undefined) and `category` (which the
report groups the score by, so 171 cases triage by root cause instead of by id).

Measured on Postgres over 171 cases from a 28-document, 138-page customer
corpus, before and after the precision work (both runs under the same `union`
extractor, so only the retrieval change is being read):

| | before | after |
|---|---|---|
| page recall | 169/171 98.8% | **170/171 99.4%** |
| document recall | 169/171 98.8% | 170/171 99.4% |
| mean rank of the needle page | 3.0, worst 101 | **1.7, worst 18** |
| mean passages per question | 23.6 | 15.2 |
| **mean characters per question** | **52,778** | **30,130** |
| MRR | 0.828 | **0.839** |
| recall@1 / @3 / @5 / @10 / @20 | 73.7 / 90.1 / 92.4 / 95.9 / 97.7% | **74.9 / 91.8 / 95.9 / 98.2 / 100.0%** |
| noise ratio | 0.825 | 0.805 |
| hit pages delivered without the needle in them | 7 | **6** |

The "after" column is at the current 32,000-character budget.
The retrieval rows are identical at 60,000 apart from cost (18.0 passages, 36,387 characters, noise 0.824); why 32,000 is the setting is below.

`recall@chars` reads 95.3 / 98.8 / 99.4 / 99.4% at 10k / 20k / 40k / 60k,
against a flat 98.8% before. The flat curve was not a better result: the old
assembler admitted an oversized page clipped to whatever characters remained, so
a page "arrived" as a few hundred characters of tail that did not contain the
needle and still scored. Each passage is now a window of at most 3,000
characters centred on the *rarest* literal it proves - which is why the last row
of the table moves in the right direction while the curve reads stricter.

The run is reproducible: `build_corpus` stamps `created_at` one second apart in
corpus order, because a server default gave every document the same timestamp
and left random uuids to decide corpus order - and with it every tie search
breaks by document order. The score moved by a case between identical runs
before that was fixed.

Before this work, the same set scored 154/171 on Postgres with 13 questions
returning no passages at all; the recall work that closed that is described in
`AGENTS.md`.

### Choosing the character budget (on answers, not on recall)

`--char-budget` sets both the budget the report is scored at and the characters the answer layer hands the engine, so one flag sweeps what cutting context costs the *answer*.
All 171 cases were run at each budget with answers graded through a live engine; 20k and 60k were run twice to establish a noise floor.

```sh
python -m app.eval_harness --corpus-dir <pdfs> --cases <evalset.json> \
  --fixture-db <scratch pg url> --char-budget 32000 --answers --json
```

| budget | answers correct (168 cases graded in every run) | delivered page recall | mean chars | mean passages |
|---|---|---|---|---|
| 10k | 147 | 163/171 | 9,886 | 5.0 |
| 20k | 151, 148 | 169/171 | 19,604 | 9.3 |
| **32k** | **149** | **170/171** | **30,130** | **15.2** |
| 40k | 147 | 170/171 | 34,684 | 17.3 |
| 60k | 152, 149 | 170/171 | 36,387 | 18.0 |

Two runs at the *same* budget disagree on 9 of 170 cases and score 3 apart, so every difference in that first column is inside the noise - McNemar against 60k gives p >= 0.227 at every budget, and 60k against its own repeat gives p = 0.508.
**Answer accuracy does not distinguish any budget from 10k up.**
So the premise 60k was set on is wrong, but so is reading a large saving into cutting the cap: mean delivered characters at a 60k cap is 36k, so the cap rarely binds and dropping it to 40k saves 5%.
It only buys tokens back once it cuts below the mean, which is also where delivered page recall starts to fall.
32,000 is the last setting that holds every retrieval number at its 60k value while cutting 17% of the characters.
20,000 buys another 10k characters a question at the cost of one delivered page, and the answer layer cannot certify that page as free.

The same measurement retired the planned LLM reranker unbuilt.
Of the 16 wrong answers at 60k, 15 had the needle page delivered and 10 of those had it at rank 1; exactly one wrong answer had it below rank 5.
Answer accuracy by needle rank reads 92% / 90% / 86% / 71% at rank 1 / 2-3 / 4-5 / 6+, and that last bucket is 7 cases holding 2 wrong answers - a perfect reranker's whole addressable ceiling, against a per-run noise floor of 3.
What the wrong answers do have in common is clipping: 7 of the 16 deliver the needle page with `needle_in_text=False`, mostly `rcv-*` cases where the 3,000-character window on a 28,000-character receiving log closes before the row the question asked about.

Answers need a live engine that honours the `passages` contract.
An engine predating it drops the field silently, so the run scores the router alone; the harness probes `/openapi.json` and says so in the report.

### Against a live database (read-only)

`--real` runs queries against a live database without writing anything - it
only reads, and rolls the session back. Use it for evidence, not in CI.

```sh
python -m app.eval_harness --real \
  --database-url 'postgresql+psycopg://dogear:dogear@localhost:5432/dogear' \
  --queries my-queries.json
```

Without `--business-id`/`--user-id` it picks the tenant owning the most ready
documents. `--queries` is required (the generated fixture questions are test
material and no longer ship); supply expectations to get a score:

```json
[{"id": "form-code", "query": "what does FAC-101-F3 cover?",
  "expect_filename": "FAC-101-F3 REV.0 ... .pdf", "expect_page": 1}]
```

`expect_filenames` / `expect_pages` take lists where more than one answer is
correct - a duplicate upload, or a log whose pages are all the same.
