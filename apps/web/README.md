# dogear-web

The dogear product UI: ask questions across long documents and get traceable answers that cite the exact source pages.

React + TypeScript + Vite, dark theme.
This is the **Phase 0 shell**: routing, layout, a typed API client, and PDF.js are wired; screens are empty shells with stub data. No real data logic yet.

## Run

Requires Node 20+.

```bash
npm install
cp .env.example .env   # then set VITE_API_BASE_URL to your API
npm run dev            # http://localhost:5173
```

Other scripts:

```bash
npm run build       # type-check + production build
npm run preview     # serve the production build
npm run typecheck   # tsc, no emit
npm run lint        # eslint
npm test            # vitest (unit)
```

## Configuration

| Env var             | Purpose                              | Default                 |
| ------------------- | ------------------------------------ | ----------------------- |
| `VITE_API_BASE_URL` | Base URL of the dogear API (no trailing slash) | `http://localhost:8000` |
| `VITE_BUSINESS_ID`  | Tenant business id, sent as `X-Business-Id` (UUID) | `00000000-0000-0000-0000-000000000001` |
| `VITE_USER_ID`      | Tenant user id, sent as `X-User-Id` (UUID)         | `00000000-0000-0000-0000-000000000002` |

## Structure

```
src/
  api/          Typed v1 API client (documents, sessions, chat SSE)
  components/   Reusable UI (NavRail, PdfViewer, EmptyState, Button, Icon)
  layout/       AppShell frame (nav rail + routed content)
  routes/       ChatView, LibraryView
  styles/       theme.css (design tokens) + global.css
```

### Routes

| Path         | Screen  | Notes                                                       |
| ------------ | ------- | ---------------------------------------------------------- |
| `/`          | Chat    | Answer + Sources strip of reference chips; a split PDF viewer opens beside it when a reference is followed. |
| `/documents` | Library | Upload affordance + document list placeholder.             |

## API client

`src/api` is a hand-written, typed client for the v1 contract:

- **Documents** - `listDocuments`, `getDocument`, `getDocumentTree`, `uploadDocument`, `documentFileUrl`
- **Sessions** - `listSessions`, `getSession`, `createSession`, `getSessionMessages`
- **Chat** - `streamChat`, an async generator over the answer SSE stream

Types in `src/api/types.ts` are derived from the documented endpoint surface. The api repo owns the authoritative OpenAPI spec; these should be reconciled against it (and ideally generated) once it is available.

## PDF viewing

`PdfViewer` renders a PDF from a URL via [react-pdf](https://github.com/wojtekmaj/react-pdf) (PDF.js) and can jump to a page - the surface for following a reference to its source. The PDF.js worker is served from the installed `pdfjs-dist` package (no CDN). Chat currently points it at a public sample PDF; swap for `documentFileUrl(id)` once uploads flow through the API.

## Design

Dark theme with a single accent - a highlighter amber (`--accent`) evoking a marked source line, tying the palette to the product's "traceable answers" promise. Reference chips render as highlighter page-tabs. Tokens live in `src/styles/theme.css`; components consume them via CSS modules and never hardcode color.
