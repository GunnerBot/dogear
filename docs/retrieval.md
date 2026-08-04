# Retrieval, without embeddings

This is the part people ask about, so it gets its own page: how a question finds the right page when there is no vector index anywhere in the system.

Three constraints, fixed from the start:

- **Vectorless.** No embeddings, no vector store, no ANN index.
- **No model call on the retrieval path.** Retrieval stays deterministic, cheap, and testable.
- **A hard context cap.** Leniency in matching is only safe because the cap is absolute.

## The scale that makes this reasonable

Per user: roughly 40 documents, 10 pages each, so about 400 pages and 800 KB of text.
Documents are private per user, so **every query is scoped to one user's 400 pages**.

The system never searches four million pages.
It searches 400 pages, millions of times.

That reframes the whole problem.
The scale risk is not search throughput, it is a query plan that touches rows outside the requesting user before narrowing.
At 400 pages, brute force is affordable and exactness is nearly free.

## Why exact matching is the point, not a limitation

Take two real supplier lot codes that differ in one character: `A7X-2481-B` and `A7X-2481-D`.

To an embedding model those are the same point in space.
The tokenizer shreds both into near-identical pieces, the vectors land on top of each other, and cosine similarity cannot tell you which one you asked about.
The single distinguishing feature - one character - is exactly what the embedding throws away.

Character-level matching separates them trivially.
And it does something an approximate index structurally cannot: it lets the system make a **guarantee**.

- It can badge a citation *proven*, because the words from your question are on that page, verbatim.
- It can say *nothing matched* as a statement of fact, not a low score dressed up as an answer.
- A miss is a **defect** with a reproducible cause, not a threshold to be tuned.

That guarantee is the product.
An identifier search that is usually right is not a traceability tool.

The corollary is honest too: exact matching cannot find a paraphrase that shares no vocabulary with your question.
See [what it does not do](../README.md#-what-it-does-not-do).

## The match form

Every page is stored twice: as text, and as `norm_text` - lowercased, alphanumerics only.

That one transformation is what unifies:

```
QS-207-F1     QS 207 F1     qs207f1     QS-207-
                                        F1        (a PDF that broke the token across a line)
```

All four normalise to `qs207f1`.
Separator noise and line-wrap damage are the two ways a real PDF hides an identifier from a naive search, and stripping every separator handles both in one line.

A model hook keeps `norm_text` in sync on every write path, because a page stored without it is silently unsearchable, and no caller can be trusted to remember.

## Two probes, one round trip

1. **Literal probe.** For every literal in the question, a normalised substring match. This is certainty, not inference.
2. **Full-text probe.** Postgres full-text over the question's words, OR'd - never AND'd.

The OR is not a detail, it was the single most user-visible defect the system ever had.
`websearch_to_tsquery` handed a whole question ANDs every content lexeme, so *"how much borax do we use"* became `much & borax & use`, and one ordinary word absent from the page returned **nothing at all**.
Real users ask questions rather than type keywords, so this fired constantly.

With the terms OR'd, ranking does the filtering the AND used to do.

That bug also demonstrates the nastiest failure mode in the whole system: the SQLite test fallback already OR'd, so the defect **passed a green test suite and failed only in production**.
The test that guards it now pins the exact tsquery string Postgres receives, rather than trusting whichever dialect the suite happens to be running against.

## Rarity, not shape

An earlier version scored candidate tokens by *shape*: digits and dashes meant "identifier", so it got weighted up.

Every consequence of that was wrong, measurably:

- `2026` classified as a code literal. It matches every form header, was exempted from the rarity test, was never trimmed, and scored 3.0 against `hyssop`'s 2.25.
- Word candidates were capped at four and ranked by **length**, which is a Latin-derivation proxy, not a rarity proxy. For *"the quantity of hyssop herb powder delivered by the supplier"* the four survivors were `receiving`, `delivered`, `quantity`, `supplier` - and `hyssop`, the only word that mattered, was thrown away.

There is now one rule for every literal, and rarity is **measured** rather than inferred.
Each literal gets one probe capped at 13 rows, and `len(rows)` is its exact page count for this tenant.
The overflow test *is* the corpus-frequency signal: no statistics table, no write path, no staleness, no extra query.

A confirmed hit scores the sum of `1 / page_count` over the literals it holds.
A full-text hit scores the fraction of the question's content words present, in a strictly lower tier.

An overflowed literal still discriminates.
It cannot pull pages in - that is what the cap means - but it keeps a floor rarity, so a page holding all three of the question's words outranks one holding only the single uncommon one.
Without that floor, every page holding the uncommon word scored identically and the tie broke on insertion order.

## Cut policy

The context budget is 32,000 characters, and **nothing is exempt from the page cap**.

Confirmed hits used to be exempt, on the reasoning that cost is no excuse for losing the answer page.
The result was a query emitting sixty-odd pages with the answer buried inside them, which loses the answer just as thoroughly and spends the entire budget doing it.

Admission order is the cut order: confirmed hits, then full-text hits, then neighbours.
The budget eats context before it eats evidence, and only neighbours are ever dropped whole.

**No single page may spend the budget.**
A receiving log exports 28,000 characters onto one page; two of those took a whole 60k budget, and every later page - including the one the user asked about - was admitted as a few hundred characters of tail.
That still scored as page recall, which is why the old numbers looked healthy.
Each passage is now a window of at most 3,000 characters centred on the **rarest** literal the page proves.

Centred on the rarest, not the longest: the longest match is usually a header word at the top of a big page, so the window closed before reaching the row the question was about.

**Byte-identical pages collapse before ranking.**
Customers re-upload; three byte-identical pairs existed in a 31-document corpus.
Both copies matched, both spent the budget, and which one got cited was decided by insertion order.

**Zero evidence abstains.**
Returning no passages used to hand the engine the trees anyway - the empty short-circuit does not fire, because the trees still have nodes - so it composed a fluent answer out of section titles and summaries with no page behind it.
All 13 zero-passage questions in the pre-fix measurement answered that way.
That was the original defect, running as the default path.

## What PageIndex is reduced to, and why

Document structure earns its place for exactly one thing: **citation labels**.
On structured forms, 71 % of cases get a genuinely distinct section title to cite (`Root Cause Analysis`, `Corrective Action Plan`, `Closure Verification`).

Everything else about it was audited and switched off.

**Node summaries: off.**
Audited against 171 ground-truthed cases, the needle was absent from its document's tree in 75.4 % of them - and **0 %** of lot numbers, item codes, person names, filename-only strings, quantity discrepancies or responsibilities appeared in *any* summary.
A summary paraphrases away precisely the tokens retrieval needs, at one model call per node.
On the worst single document that was 1,001 calls.

**Node text: off.**
Nothing read it. It was serialised into the tree, persisted, and re-sent on every chat turn - a 200,000-character log shipped in full, per question, unread.
It was the third stored copy of the same bytes.

**The node-level router catalog: deleted.**
It emitted 238,199 tokens per question, which does not fit the router model's context window - so the routing call was *failing on every question* and silently falling back to "search everything".
One description per document is 2,681 tokens.

That is the pattern worth taking from this repo: three mechanisms that all looked like sophistication, each measured, each removed, and retrieval got better.

## What the numbers say

Measured on Postgres over 171 ground-truthed cases from a 28-document, 138-page real corpus, before and after the precision work.
Both runs use the same extractor, so only the retrieval change is being read.

| | before | after |
| --- | --- | --- |
| page recall | 169/171 (98.8 %) | **170/171 (99.4 %)** |
| mean rank of the needle page | 3.0, worst 101 | **1.7, worst 18** |
| mean passages per question | 23.6 | 15.2 |
| **mean characters per question** | **52,778** | **30,130** |
| MRR | 0.828 | **0.839** |
| recall@1 / @3 / @5 / @10 / @20 | 73.7 / 90.1 / 92.4 / 95.9 / 97.7 % | **74.9 / 91.8 / 95.9 / 98.2 / 100.0 %** |

Before the recall work that preceded all of this, the same set scored 154/171, with 13 questions returning no passages at all.

### The metric correction that made the rest possible

The original headline was binary page recall with an unbounded K: *did the page reach the context at all*, where K was whatever the character budget admitted - mean 24 passages, worst 106.

**Any such metric can be driven to 100 % by admitting more**, which is exactly what had happened.
Recall read 98.8 % while the answer page sat at position 89 of 96, and models do not read position 89 the way they read position 2.

So the report splits the two failures that number was hiding:

- **Ranking quality**, measured *before* the cap: `recall@k` at k = 1, 3, 5, 10, 20, plus MRR.
- **Delivered context**, measured *after* truncation: `recall@character-budget` at 10k / 20k / 40k / 60k, plus passages, characters, and noise ratio.

Characters, not page count, are the binding constraint: real pages run from about 400 to about 64,000 characters, so ranking five pages well is worth nothing if one of them is 64k.

One more piece of naming honesty, which the report prints in its own output: 147 of the 171 cases have exactly one correct page, so `recall@k` is hit-rate@k there.
It is genuinely recall only for the repetitive logs that carry several acceptable pages.

### The operating point was chosen on answers, not on recall

All 171 cases were run at 10k / 20k / 32k / 40k / 60k with answers graded through a live engine, and 20k and 60k were run twice to establish a noise floor.

| budget | answers correct (168 graded in every run) | delivered page recall | mean chars |
| --- | --- | --- | --- |
| 10k | 147 | 163/171 | 9,886 |
| 20k | 151, 148 | 169/171 | 19,604 |
| **32k** | **149** | **170/171** | **30,130** |
| 40k | 147 | 170/171 | 34,684 |
| 60k | 152, 149 | 170/171 | 36,387 |

Two runs at the *same* budget disagree on 9 of 170 cases and score 3 apart.
Every difference in that column is inside the noise: McNemar against 60k gives p >= 0.227 at every budget, and 60k against its own repeat gives p = 0.508.

**Answer accuracy does not distinguish any budget from 10k up.**
So the premise 60k was originally set on is wrong - and so is reading a large saving into cutting the cap, because mean delivered characters at a 60k cap is 36k, so the cap rarely binds.
32,000 is the last setting that holds every retrieval number at its 60k value while cutting 17 % of the characters.

### A planned feature this measurement deleted

An LLM reranker was queued, conditionally, to fix the answer page landing at rank 89.
Deterministic ranking took mean rank to 1.7 first, and then the answer measurement closed the question entirely.

Of the 16 wrong answers at 60k, **15 had the needle page delivered, and 10 of those had it at rank 1**.
Exactly one wrong answer had it below rank 5.
Answer accuracy by needle rank reads 92 % / 90 % / 86 % / 71 % at rank 1 / 2-3 / 4-5 / 6+ - and that last bucket is 7 cases holding 2 wrong answers.

A perfect reranker's entire addressable ceiling was those 2 cases, against a per-run noise floor of 3.
It was never built.

Noise got the same treatment.
The noise ratio is 0.805 - most delivered passages are neither the needle page nor its neighbour - but restricted to the 163 cases whose page was delivered at both 10k and 60k, the scores are 148 against 150.
Tripling the irrelevant context neither helped nor hurt, because at mean rank 1.7 that noise sits *below* the evidence.
It costs tokens, which is what the budget is for. It does not cost answers.

### What actually remains wrong

7 of the 16 wrong answers deliver the needle page with the needle **not in the delivered text**.
The page arrives at rank 1 and the 3,000-character window it was clipped to closes before the row the question asked about, almost always on a 28,000-character receiving log.

That is a clipping problem, not a retrieval one, and it is one constant away from the budget.
Naming it is more useful than hiding it.

## Running the harness yourself

```sh
cd apps/api
pytest tests/test_eval_harness.py     # the CI gate: generated fixtures, no key, no network
```

The generated fixture corpus is the gate, not the headline, because generated fixtures can only measure failure shapes somebody thought to plant.
It stays because it covers adversarial shapes the real corpus happens not to contain: a one-character decoy, a line-break split, a two-character needle, a page over the character budget.

The primary number comes from a real corpus, which is not in this repository and should not be - a real corpus carries customer data.
Point the harness at your own:

```sh
python -m app.eval_harness \
  --corpus-dir /path/to/pdfs --cases /path/to/evalset.json \
  --fixture-db 'postgresql+psycopg://eval:eval@localhost:55432/eval'
```

Every report ends with the dialect that produced it, and off Postgres it **names the failure classes that run could not have detected**.
A gate that cannot fail on the production defect is worse than no gate, and that is not hypothetical - the AND'd tsquery defect passed a green SQLite suite.
