<h1 align="center">dogear</h1>

<p align="center">
  <b>Ask your documents anything. It dog-ears the exact page.</b>
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
  <img alt="No embeddings" src="https://img.shields.io/badge/embeddings-none-8A2BE2">
  <img alt="Python 3.11" src="https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white">
  <img alt="React 19" src="https://img.shields.io/badge/react-19-61DAFB?logo=react&logoColor=black">
  <img alt="Postgres 16" src="https://img.shields.io/badge/postgres-16-4169E1?logo=postgresql&logoColor=white">
  <img alt="One command" src="https://img.shields.io/badge/docker%20compose-up-2496ED?logo=docker&logoColor=white">
</p>

A document is dead storage until someone can ask it a question.

Your PDFs are searchable in the sense that Ctrl-F is searchable: you have to already know the word, already know the file, and already know it was spelled the way you remember. Everything past that - which lot was short, what the kettle liner is made of, which machine carries that serial - is a person opening files one at a time.

dogear makes a pile of documents answerable. Ask in plain English, get an answer, and **every claim links to the exact page it came from**, with the source PDF opening beside it and the matching words highlighted. When the evidence is literally there, the citation is badged as proven. When nothing matched, it says so instead of inventing something.

It does this with **no embeddings, no vector store, no ANN index**. That is not an apology, it is the reason the guarantee holds. [Here is why.](#-why-vectorless-is-the-point)

<p align="center">
  <img src="docs/img/library.png" alt="The dogear library listing four ready documents with page counts and status" width="100%">
</p>

<p align="center"><i>Drop documents in. Once they are <code>ready</code>, they are answerable and citable.</i></p>

## ⚡ Quickstart

You need Docker and an OpenAI API key. Nothing else.

```sh
git clone https://github.com/GunnerBot/dogear.git
cd dogear
cp .env.example .env          # then put your key in OPENAI_API_KEY
docker compose up --build     # first build takes a few minutes
```

Then open **<http://localhost:5273>**.

Upload a PDF (or drag in the four sample documents from [`docs/sample-docs/`](docs/sample-docs)), wait for the status to go `indexing` -> `ready`, and ask something.

The samples are a small synthetic quality-management corpus for a fictional "ABC LLC" - a preventive-maintenance schedule, two equipment SOPs, and a raw-material receiving log. They are there so the demo works the moment you clone. Try:

| Ask this | What it exercises |
| --- | --- |
| *Which piece of equipment has serial number 25078006C64ZH?* | An exact identifier match, cited to the table row it sits in |
| *What is the expiry date for lot A7X-2481-D?* | Three lot codes that differ by one character. Only one is the answer |
| *What is the jacketed kettle's inner vessel made of?* | An ordinary question, answered out of a spec table |
| *What is our policy on unicorn grooming?* | An honest "nothing matched" rather than a fluent guess |

Ports, models, and the dev tenant are all in [`.env.example`](.env.example), documented line by line. Nothing collides with the usual 5432/9000/8000 by default.

## 📋 What you get

| | |
| --- | --- |
| 📎 **Page-exact citations** | Every reference resolves to a document and a page. Click it and the PDF opens there, with the matching passage highlighted in the text layer. |
| ✅ **Proven, not plausible** | A citation is badged *exact match on this page* only when the words from your question are verbatim on that page. A structural guess shows nothing rather than dressing itself up as evidence. |
| 🚫 **Honest abstention** | Zero lexical evidence returns "nothing matched" without ever calling the model. Twelve irrelevant pages is how a confident wrong answer gets made. |
| 🔍 **Vectorless retrieval** | Postgres full-text and normalised substring matching, ranked by measured per-tenant rarity. Deterministic, and no model call anywhere on the retrieval path. |
| 📄 **Per-page OCR** | A scanned page inside a mostly-text PDF gets OCR'd on its own. Every page records how its text was obtained, so a page that came back empty is diagnosable. |
| 🧭 **Visible reasoning** | The answer streams behind a live trace of which documents were read and searched, so a 20-second wait shows work instead of a spinner. |
| 🏢 **Tenancy from the start** | Every database read is scoped by business and owner, in one file, with its own test. Not a retrofit. |
| 📐 **Measured, not vibed** | 171 ground-truthed cases, recall@k, MRR, recall@character-budget, noise ratio. Three planned features were deleted because the numbers said so. |

## 🏗 How it works

Two paths. Ingest happens once per document, off the request path. Query happens on every question, and never calls a model to decide what to retrieve.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/flow-dark.png">
    <img alt="Two paths: ingest runs upload, api, worker, engine /index, normalise, per-page OCR into structure and per-page text, both written to Postgres; query runs a question through the api's lexical search, which reads the same Postgres and gates on whether evidence was found - no evidence abstains without a model call, evidence goes to engine /retrieve, the answer, and the web UI" src="docs/img/flow-light.png" width="100%">
  </picture>
</p>

<details>
<summary>Diagram source</summary>

```mermaid
flowchart TB
  subgraph ingest["📥 Ingest"]
    direction TB
    U["PDF or .docx upload"] --> API["api: store file,<br/>enqueue job"]
    API --> W["worker claims job<br/>(SKIP LOCKED)"]
    W --> E["engine /index"]
    E --> NORM["normalise to a<br/>text-bearing PDF"]
    NORM --> OCR["per-page OCR<br/>only where text is missing"]
    OCR --> TREE["structure:<br/>titles + page ranges"]
    OCR --> PAGES["per-page text"]
    TREE --> DB[("Postgres")]
    PAGES --> DB
  end

  subgraph query["❓ Query"]
    direction TB
    Q["your question"] --> LEX["api: literal probe +<br/>full-text, ranked by rarity"]
    LEX --> DB
    LEX --> GATE{"evidence<br/>found?"}
    GATE -->|"no"| ABS["'nothing matched'<br/>no model call"]
    GATE -->|"yes"| RET["engine /retrieve<br/>trees + proven passages"]
    RET --> ANS["answer with inline<br/>citation markers"]
    ANS --> UI["web: answer, sources,<br/>PDF open at the page"]
  end
```

</details>

Three services, and the split is deliberate:

- **`apps/api`** - FastAPI, Postgres, object storage. Owns tenancy, the lexical index, and all retrieval decisions.
- **`apps/engine`** - stateless. PDF normalisation, per-page OCR, structure inference, and the single answer call. No database, no knowledge of tenants.
- **`apps/web`** - React and Vite. The library, the chat, and the split-view PDF.js reader that follows a citation to its page.

Full detail, including the contracts between them and why each rule exists, is in [`docs/architecture.md`](docs/architecture.md).

## 🧬 Why vectorless is the point

Two real supplier lot codes: `A7X-2481-B` and `A7X-2481-D`.

To an embedding model, those are the same point in space. The tokenizer shreds both into near-identical pieces, the vectors land on top of each other, and cosine similarity cannot tell you which one you asked about. **The single distinguishing feature is one character, and that is exactly what the embedding throws away.**

Character-level matching separates them trivially. More importantly, it lets the system make a promise an approximate index structurally cannot:

- It can badge a citation **proven**, because the words from your question are on that page, verbatim.
- It can say **nothing matched** as a fact, not as a low similarity score rounded up into a paragraph.
- A miss is a **defect** with a reproducible cause, not a threshold to tune.

That guarantee is the product. An identifier search that is usually right is not a traceability tool.

It works because the numbers are small in the direction that matters. Documents are private per user, so a query is scoped to roughly 400 pages, not to everything. The system never searches four million pages; it searches 400 pages, millions of times. At that size, exactness is nearly free.

Retrieval also has to survive real PDFs, so every page is stored in a match form - lowercased, alphanumerics only:

```
QS-207-F1     QS 207 F1     qs207f1     QS-207-
                                        F1       (extraction broke the token across a line)
```

All four normalise to `qs207f1`. Separator noise and line-wrap damage are the two ways a real document hides an identifier, and stripping every separator handles both.

The mechanism, the measurements, and three sophisticated-looking features that were deleted for failing to earn their keep are in [`docs/retrieval.md`](docs/retrieval.md).

## 📊 What the numbers say

171 ground-truthed cases over a 28-document real corpus, on Postgres, before and after the precision work:

| | before | after |
| --- | --- | --- |
| page recall | 169/171 (98.8 %) | **170/171 (99.4 %)** |
| mean rank of the answer page | 3.0, worst 101 | **1.7, worst 18** |
| mean characters sent per question | 52,778 | **30,130** |
| recall@1 / @5 / @20 | 73.7 / 92.4 / 97.7 % | **74.9 / 95.9 / 100.0 %** |

The more useful finding is what got **removed**. Node summaries: audited across 171 cases, and 0 % of lot numbers, item codes, or person names appeared in any summary - a summary paraphrases away exactly the tokens retrieval needs, at one model call per node. The node-level router catalog: 238,199 tokens per question, over the model's context window, so it was failing silently on every question and falling back to "search everything". An LLM reranker: measured against its own addressable ceiling of 2 cases, against a per-run noise floor of 3, and never built.

Three mechanisms that all looked like sophistication. Each measured, each deleted, and retrieval got better.

## 📸 More of the app

<p align="center">
  <img src="docs/img/indexing.png" alt="The library while four documents are indexing, with a banner and an indeterminate progress bar in each status pill" width="100%">
</p>

<p align="center"><i>Indexing is honest about not knowing: the server reports no percentage, so the UI reassures rather than faking a bar.</i></p>

<p align="center">
  <img src="docs/img/abstain.png" alt="dogear answering that it could not find anything, with an empty sources panel reading 'No sources - this answer is not backed by a cited page'" width="100%">
</p>

<p align="center"><i>Nothing matched, said plainly. No model call was made, and the sources panel says outright that no page backs this.</i></p>

### On these screenshots

They are the states this repository could photograph without an API key of its own, taken against the four synthetic sample documents in [`docs/sample-docs/`](docs/sample-docs). There is deliberately **no screenshot of a cited answer**, because producing one means spending someone's tokens, and a doctored or borrowed one would be worth less than its absence. What was and was not verified is spelled out below.

## ✅ What has been verified, and what needs your key

Run against a fresh build of this repository, with the four sample documents and nothing else:

| | |
| --- | --- |
| ✅ `docker compose up` brings the stack up | Postgres, MinIO with its bucket, engine, api, worker, and the web UI, on ports that do not collide with a stock Postgres or MinIO |
| ✅ All 9 migrations apply | On a fresh volume, in order, to head |
| ✅ Upload and ingest | All four PDFs uploaded, indexed, and reached `ready`; per-page text landed in `document_page`, and page counts show in the library |
| ✅ Lexical retrieval, with proof | The serial, the one-character lot code, and `SUS304` each come back as `match=lexical` - found verbatim on the cited page. No model call is involved in any of it |
| ✅ Honest abstention | A question with no lexical evidence returns zero passages and abstains without ever calling the engine, as pictured above |
| 🔑 **The answer itself needs your key** | Retrieval is deterministic and keyless, but composing the answer is one model call. Put a valid `OPENAI_API_KEY` in `.env` and the citation chips, the proven badges, and the split-view PDF light up |

Everything except that last row is deterministic, which is the point of the design: the part that decides *what the evidence is* does not depend on a model, so it can be tested, measured, and trusted on its own.

## 🙅 What it does not do

Honest limits, because the ones above are only believable if these are stated too.

- **Handwriting.** OCR here is Tesseract on printed text. A handwritten annotation on a form is not recovered, and a handwriting-heavy page comes back as noise that would pollute the index. Measured and deliberately not chased.
- **Anything but English.** The OCR container installs `eng` only, and nothing selects a language per document, so a scanned page in another language returns plausible-looking garbage with no error. This is a known gap, not a subtlety.
- **Paraphrase with no shared vocabulary.** This is the real cost of being vectorless. Ask *"what keeps the tank from over-pressurising"* about a document that only ever says "relief valve", and if no other question word lands on that page, exact matching has nothing to match. An embedding would blur the two together. That blurring is also what makes it unable to tell two lot codes apart, so it is a trade, not an oversight.
- **Figures and diagrams.** A page with 300 characters of text and a mold diagram is indexed on the text. Recovering the diagram's labels needs full-page re-OCR, which measured out at two useful words buried in noise.
- **Tables as structure.** Table text is indexed and citable, but the system does not reconstruct rows and columns as data. It will find and quote the row; it will not compute over the column.
- **Auth.** There is no identity provider yet. Tenancy is fully enforced on every query, but the tenant arrives in a request header behind an `IdentityProvider` protocol, waiting for a real IdP to implement it. Do not expose this to the internet as-is.
- **Streaming answers from the model.** The engine returns a complete answer and the api tokenizes it out over SSE, so the typing effect is real-time but the wait before it is not hidden.

## 📁 Layout

```
dogear/
├── apps/
│   ├── api/         FastAPI + Postgres: tenancy, lexical index, retrieval, chat SSE
│   ├── engine/      stateless: PDF normalisation, per-page OCR, structure, the answer call
│   └── web/         React + Vite: library, chat, split-view PDF reader
├── docs/
│   ├── architecture.md    the two paths, the seams, and why each rule exists
│   ├── retrieval.md       vectorless retrieval, measured, including what was deleted
│   ├── sample-docs/       4 synthetic PDFs so the demo works on a fresh clone
│   ├── diagrams/          the generator behind the hand-drawn diagrams
│   └── img/               screenshots and diagrams used above
├── docker-compose.yml     the whole stack, one command
└── .env.example           every variable, documented
```

Each app carries its own `README.md` for local development without Docker, and an `AGENTS.md` recording the sharp edges in detail - including the defect that produced each rule. Those are the most useful files in the repository if you intend to change anything.

## 🛠 Development

Each service runs standalone, and the test suites need no key, no network, and no Postgres.

```sh
cd apps/api    && pip install -e '.[dev]' && pytest
cd apps/engine && pip install -r requirements.txt && pytest
cd apps/web    && npm install && npm test && npm run lint
```

The sample PDFs are generated from HTML by [`docs/sample-docs/src/build.sh`](docs/sample-docs/src/build.sh), and the diagrams above by [`docs/diagrams/build.sh`](docs/diagrams/build.sh), so both are reproducible rather than a set of opaque binaries.

## 🙏 Built on

- [PageIndex](https://github.com/VectifyAI/PageIndex) (MIT) for hierarchical document structure
- [LiteLLM](https://github.com/BerriAI/litellm), so switching model provider is a config change
- [OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF) and Tesseract for per-page OCR
- [PDF.js](https://mozilla.github.io/pdf.js/) via [react-pdf](https://github.com/wojtekmaj/react-pdf) for the reader and the highlight layer
- Postgres full-text search and `pg_trgm`, doing the job an embedding index is usually hired for

## 📄 License

MIT. See [LICENSE](LICENSE).
