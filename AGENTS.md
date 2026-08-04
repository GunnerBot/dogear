# Project agent memory

dogear - a vectorless document-QA monorepo. Three apps, one compose stack.
This file holds the knowledge that spans the apps; each app has its own `AGENTS.md`
with far more detail on its internals, and those are the ones to read before
changing anything inside `apps/`.

## Layout

```
apps/api/     FastAPI + Postgres: tenancy, lexical index, retrieval, chat SSE
apps/engine/  stateless: PDF normalisation, per-page OCR, structure, the answer call
apps/web/     React + Vite: library, chat, split-view PDF reader
docs/         architecture.md, retrieval.md, sample-docs/, img/
```

The three apps were three separate repositories before this monorepo. Their
`README.md`/`AGENTS.md` still describe running each one standalone, which works;
the compose file at the root is what runs them together.

## Build / test / run

- Whole stack: `docker compose up --build`, then <http://localhost:5273>. Needs
  `OPENAI_API_KEY` in `.env` (copy `.env.example`) for indexing and answers.
- `apps/api`: `pip install -e '.[dev]' && pytest` - in-memory SQLite, no Postgres needed.
- `apps/engine`: `pip install -r requirements.txt && pytest` - no PageIndex or key needed.
- `apps/web`: `npm install && npm test && npm run lint && npm run typecheck`.
- Sample PDFs: `docs/sample-docs/src/build.sh` regenerates them from HTML with
  headless Chrome. The PDFs are committed; the HTML is the source of truth.

## Compose sharp edges

- **The compose project is pinned to `dogear`** (`name: dogear`) and every host
  port is overridable from `.env`, defaulting off the usual numbers: web 5273,
  api 8100, Postgres 55433, MinIO 9100/9101. This is deliberate - the stack has
  to be able to run beside another Postgres/MinIO/api on 5432/9000/8000 without
  colliding on ports, container names, or volumes.
- **`api` and `worker` are two services built from the same context, so they are
  two images.** `docker compose build api` does *not* rebuild the worker, and the
  worker is what runs the ingestion pipeline - so a worker-side change appears to
  have no effect until you build both. Build `api worker` together, always.
- **`CORS_ORIGINS` must name the web origin**, including its port, or the browser
  cannot read the SSE `/chat` stream. Compose derives it from `DOGEAR_WEB_PORT`.
- **The web image bakes its config at build time.** Vite inlines `VITE_*`, so the
  API base URL is a build arg, not a runtime env var. Changing `DOGEAR_API_PORT`
  requires `docker compose build web`, not just a restart.
- `nginx.conf` needs `try_files $uri /index.html` or a hard reload of a
  client-side route (`/documents`) 404s.

## Cross-app contracts worth knowing

- The engine's `/index` response carries `pages` (one entry per page of the PDF
  actually indexed) but has **never** carried a `page_count` field. The api's
  worker derives the document's page count from `len(pages)`; reading a
  `page_count` field alone left every real document's count null and the
  library's Pages column showing "-". A blank page still counts as a page, which
  is why the count comes from `pages` and not from the rows `replace_pages`
  writes (it drops blank ones, since an empty page has nothing to search).
- Retrieval is **keyless and deterministic**: the lexical path makes no model
  call, so upload, indexing, per-page text, search, and the abstention path can
  all be verified end to end without an API key. Only composing the answer needs
  one. When debugging, use that split - `app.search.search_passages` against the
  live database tells you whether retrieval or the answer step is at fault.
- An invalid `OPENAI_API_KEY` does **not** fail indexing. Structure inference
  degrades to a flat one-node-per-page tree and the document still reaches
  `ready`, so "documents indexed fine but every question 502s" is the signature
  of a bad key, not of a broken pipeline.

## Public-repo constraints

This repository is public. Two rules that are not obvious from the code:

- **No customer documents.** The corpus the accuracy numbers were measured on is
  a real customer's and is deliberately absent; the harness takes it as a path.
  The only documents committed here are the four synthetic "ABC LLC" PDFs under
  `docs/sample-docs/`, which exist so the demo is reproducible on a fresh clone.
- **Screenshots must come from the synthetic corpus.** Any image showing a real
  company name, a "Confidential" stamp, or a real document filename cannot ship.
  `docs/img/` was shot against the sample documents only.
