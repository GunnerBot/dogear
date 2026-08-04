"""Thin wrapper around PageIndex OSS wired to OpenAI via LiteLLM.

PageIndex (https://github.com/VectifyAI/PageIndex, MIT) has no PyPI package,
so it is placed on the import path (see Dockerfile / README) and imported here.
This module owns the single point where PageIndex config is assembled from the
service Settings, keeping the LLM model swap in exactly one place.

``build_tree`` decodes the request's PDF source, calls PageIndex to build the
hierarchical tree, and maps the result into the typed ``DocumentTree``. Real
failure modes (bad input, missing key, PageIndex error) surface as typed
``HTTPException`` responses rather than crashes.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
import statistics
import threading
from io import BytesIO
from typing import Iterator

from fastapi import HTTPException, status
from pydantic import ValidationError

from . import convert
from .config import Settings
from .models import (
    DocumentTree,
    IndexRequest,
    IndexResponse,
    PageText,
    Passage,
    Reference,
    RetrieveRequest,
    RetrieveResponse,
    TraceStep,
    TreeNode,
)

logger = logging.getLogger(__name__)

try:
  import pageindex  # type: ignore
  from pageindex.utils import ConfigLoader  # type: ignore

  PAGEINDEX_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only without the dep
  pageindex = None  # type: ignore
  ConfigLoader = None  # type: ignore
  PAGEINDEX_AVAILABLE = False
  logger.warning(
      "PageIndex not importable; endpoints will run but indexing is disabled."
  )

# The retrieve path drives OpenAI directly through litellm's async
# ``acompletion`` (not PageIndex's sync ``llm_completion``): a slow socket then
# parks on the event loop instead of pinning an anyio worker thread, so one
# process can hold hundreds of concurrent OpenAI waits. Imported independently
# of PageIndex - retrieve reasoning is pure prompt glue over supplied trees and
# needs only the litellm seam - but retrieve still gates on PAGEINDEX_AVAILABLE.
# ``completion`` is the sync twin, used only by the index path's one-sentence
# description call. PageIndex's own ``llm_completion`` would do, but it retries
# ten times with no timeout, which is not something to hang an ingest on.
try:
  from litellm import acompletion, completion  # type: ignore
except ImportError:  # pragma: no cover - exercised only without the dep
  acompletion = None  # type: ignore
  completion = None  # type: ignore

# PDF files start with this magic marker; used to reject non-PDF bytes early.
_PDF_MAGIC = b"%PDF"


def _require_pdf(head: bytes) -> None:
  """Reject empty or non-PDF input at the trust boundary (raises 422)."""
  if not head:
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="PDF is empty.",
    )
  if not head.startswith(_PDF_MAGIC):
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Input does not look like a PDF (missing %PDF header).",
    )


def _to_tree_node(node: dict) -> TreeNode:
  """Map one PageIndex structure node (and its children) onto ``TreeNode``.

  PageIndex emits nodes as dicts with ``title``, ``node_id``, ``start_index``,
  ``end_index`` and a nested ``nodes`` list. The shapes line up 1:1, so mapping
  is a direct field copy plus recursion. Node text and summaries are both off
  (see ``_build_opt``), so neither key is read.
  """
  return TreeNode(
      node_id=node["node_id"],
      title=node["title"],
      start_index=node["start_index"],
      end_index=node["end_index"],
      nodes=[_to_tree_node(child) for child in node.get("nodes", [])],
  )


def _page_nodes(pages: list[PageText]) -> list[TreeNode]:
  """Build a flat one-node-per-page tree from already-extracted page text.

  PageIndex infers a hierarchy with an LLM, and on some real documents that
  inference has nothing to find (a repetitive form log) or dead-ends outright (a
  spreadsheet export too dense for the model's output budget). Those are not bad
  documents - they are documents with no hierarchy - and failing them would hide
  their contents from every downstream search. This is the deterministic floor:
  no LLM and page-exact citations. The words themselves ride back in
  ``IndexResponse.pages``, which is what the caller's lexical index is built
  from, so the nodes carry none. ``node_id`` matches PageIndex's own zero-padded
  scheme so callers see one node shape.
  """
  return [
      TreeNode(
          node_id=str(page.page_no - 1).zfill(4),
          title=f"Page {page.page_no}",
          start_index=page.page_no,
          end_index=page.page_no,
      )
      for page in pages
  ]


# A document is treated as a repetitive log when consecutive pages share most of
# their vocabulary. Measured over a real customer's 34-document corpus: the
# seven genuine logs score a median consecutive-page word Jaccard of 0.93-1.00,
# and every document with real structure scores <= 0.75, so the threshold sits
# in that gap - it fires on exactly those seven, with no false positives. The
# page floor keeps the test off short documents, where the median is a single
# noisy sample and inference is both cheap and where its value comes from.
_LOG_MIN_PAGES = 5
_LOG_SIMILARITY = 0.85

_WORD = re.compile(r"[a-z0-9]+")


def _is_repetitive(pages: list[PageText]) -> bool:
  """Report whether the pages are one form repeated - a log, not a hierarchy.

  PageIndex spends full TOC inference on these and returns nothing usable: on
  the real corpus every such document came back as one node per page, each with
  an identical title and overlapping page ranges. Decided from page text alone,
  before any LLM call, so the document goes straight to ``_page_nodes``.
  """
  if len(pages) < _LOG_MIN_PAGES:
    return False
  words = [set(_WORD.findall(page.text.lower())) for page in pages]
  sims = [
      len(a & b) / len(a | b) if a and b else 0.0
      for a, b in zip(words, words[1:])
  ]
  return statistics.median(sims) >= _LOG_SIMILARITY


def _mark_ocr_failure(
    sources: list[str],
    wanted: list[int],
    texts: list[str],
    doc_id: str,
    exc: HTTPException,
) -> None:
  """Record on the pages themselves that OCR was needed and did not happen.

  A page that needed OCR and did not get it must never be indexed as an
  ordinary empty page - a silently empty page is exactly the failure this
  detection exists to remove. Each affected page carries the reason in its
  ``source``, and the warning names the document and the pages, so the gap is
  visible in the log and re-processable from the stored provenance.

  The typed failure still stands when the whole document is unreadable: there
  is nothing left to return then, so the caller gets 503/422/504 as before.
  """
  if not any(text.strip() for text in texts):
    raise exc
  source = (
      convert.PAGE_OCR_UNAVAILABLE
      if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
      else convert.PAGE_OCR_FAILED
  )
  for page_no in wanted:
    sources[page_no - 1] = source
  logger.warning(
      "OCR did not run for doc_id=%s pages %s (%s); indexing them with no "
      "text, marked %s.",
      doc_id,
      wanted,
      exc.detail,
      source,
  )


def _relabel_after_ocr(
    texts: list[str], sources: list[str], wanted: list[int], doc_id: str
) -> list[str]:
  """Re-derive page provenance against the text the OCR'd PDF now yields.

  ``PAGE_OCR`` claims the page's words came out of OCR, which holds only
  because ``convert.ocr_pdf`` runs ``--force-ocr``: it has no skip path, so
  every page in ``wanted`` was rasterized and read. Under a mode that can
  decline a page (``--skip-text`` did, for any page with 1-15 characters) the
  page keeps its old text and this label becomes a lie a debugger then chases.
  """
  ocr_pages = set(wanted)
  relabelled = []
  for page_no, text in enumerate(texts, start=1):
    if page_no in ocr_pages:
      relabelled.append(
          convert.PAGE_OCR if text.strip() else convert.PAGE_OCR_EMPTY
      )
    elif page_no <= len(sources):
      relabelled.append(sources[page_no - 1])
    else:
      relabelled.append(convert.PAGE_TEXT_LAYER)
  empty = [
      page_no
      for page_no, source in enumerate(relabelled, start=1)
      if source == convert.PAGE_OCR_EMPTY
  ]
  if empty:
    logger.warning(
        "OCR returned no text for doc_id=%s pages %s; they are indexed empty "
        "and marked %s.",
        doc_id,
        empty,
        convert.PAGE_OCR_EMPTY,
    )
  return relabelled


def _parse_json(text: str) -> dict:
  """Parse a JSON object from an LLM response, tolerating markdown fences.

  Raises ``ValueError`` if no JSON object can be recovered, so callers decide
  whether that is fatal (answer step) or recoverable (router falls back).
  """
  stripped = text.strip()
  if stripped.startswith("```"):
    # Take the body of the first fenced block and drop an optional ```json tag.
    stripped = stripped.split("```")[1]
    if stripped.startswith("json"):
      stripped = stripped[4:]
  parsed = json.loads(stripped)
  if not isinstance(parsed, dict):
    raise ValueError("Expected a JSON object.")
  return parsed


def _iter_nodes(nodes: list[TreeNode]) -> Iterator[TreeNode]:
  """Yield every node in a tree, depth-first (parents before children)."""
  for node in nodes:
    yield node
    yield from _iter_nodes(node.nodes)


def _node_line(node: TreeNode) -> str:
  """Render one node as a single compact line: its title and page range.

  Summaries are no longer generated. A tree indexed before that still carries
  one, and using it costs nothing while those trees exist, so it is appended
  when present rather than being padded with a "(no summary)" placeholder.
  """
  line = f"{node.title} (pages {node.start_index}-{node.end_index})"
  return f"{line}: {node.summary}" if node.summary else line


def _doc_label(tree: DocumentTree) -> str:
  """Render a document's identity for a prompt: its id plus its filename.

  The filename matters on its own: a rare literal (a form code, a part number)
  often appears only there, and without it the model sees nothing but a UUID.
  """
  if not tree.title:
    return f"[doc {tree.doc_id}]"
  return f'[doc {tree.doc_id}][file "{tree.title}"]'


def _render_catalog(trees: list[DocumentTree]) -> str:
  """One block per document: id, filename, and its one-sentence description.

  This replaced a line per *node*. Measured over a real customer's 32-document
  corpus, the node catalog was 172,831 tokens per question - past the router
  model's context window, so the call was failing and silently falling back to
  searching everything. One description per document is 2,681.

  A document with no description is omitted entirely; ``_route`` selects those
  unconditionally rather than asking the model to route on nothing.
  """
  blocks = []
  for tree in trees:
    if not tree.description:
      continue
    header = f"doc_id: {tree.doc_id}"
    if tree.title:
      header += f'\nfilename: "{tree.title}"'
    blocks.append(f"{header}\ndescription: {tree.description}")
  return "\n\n".join(blocks)


def _render_sections(trees: list[DocumentTree]) -> str:
  """One line per node with its doc_id + node_id, for the answer/search step."""
  lines = []
  for tree in trees:
    label = _doc_label(tree)
    for node in _iter_nodes(tree.nodes):
      lines.append(f"{label} node_id={node.node_id} | {_node_line(node)}")
  return "\n".join(lines)


def _render_passages(
    passages: list[Passage], trees: list[DocumentTree]
) -> str:
  """Render verbatim excerpts as labelled blocks, bounded by a char budget.

  Each block names its document (id + filename) and page so the model can cite
  the covering section and state the page. Passages for a doc that was not
  supplied are dropped - the answer may only cite real trees.

  The budget bounds the prompt by dropping whole passages, never by cutting one.
  The caller clips each passage around its own match, so slicing the text again
  here would amputate the very literal the passage exists to carry, mid-token
  and with no error anywhere. Overflow is the caller exceeding its own budget:
  that is logged and the remaining passages are dropped intact.
  """
  titles = {tree.doc_id: tree.title for tree in trees}
  blocks: list[str] = []
  used = 0
  for passage in passages:
    if passage.doc_id not in titles:
      continue
    title = titles[passage.doc_id]
    label = f"[doc {passage.doc_id}]"
    if title:
      label += f'[file "{title}"]'
    text = passage.text.strip()
    if not text:
      continue
    if used + len(text) > _PASSAGE_CHAR_BUDGET:
      logger.warning(
          "Passages exceed the %d-char budget at doc_id=%s page %d; dropping "
          "the rest whole rather than cutting one mid-literal.",
          _PASSAGE_CHAR_BUDGET,
          passage.doc_id,
          passage.page_no,
      )
      break
    used += len(text)
    blocks.append(f"{label} page {passage.page_no}\n{text}")
  return "\n\n".join(blocks)


def _force_include(
    trees: list[DocumentTree],
    selected: list[DocumentTree],
    passages: list[Passage],
) -> list[DocumentTree]:
  """Add back any document a passage came from, whatever the router decided.

  The router reasons over titles and summaries, so it routinely drops the one
  document whose body actually contains a rare literal. A passage is proof the
  string is there, and proof outranks a guess: that document is never dropped.
  Original tree order is preserved, and with no passages this is a no-op.
  """
  forced = {passage.doc_id for passage in passages}
  if not forced:
    return selected
  chosen = {tree.doc_id for tree in selected}
  return [
      tree for tree in trees if tree.doc_id in chosen or tree.doc_id in forced
  ]


def _build_trace(
    trees: list[DocumentTree], references: list[Reference]
) -> list[TraceStep]:
  """Reconstruct a faithful trace of the retrieval, grouped by document.

  PageIndex OSS exposes no tree-search visit log (its ``retrieve.py`` is only
  tool functions), so the trace is rebuilt from what the answer step actually
  used: each consulted doc yields a ``read_structure`` step, and the page
  ranges of the nodes it cited yield a ``read_pages`` step. Honest, not
  fabricated - only structures read and pages actually cited appear.
  """
  refs_by_doc: dict[str, list[Reference]] = {}
  for ref in references:
    refs_by_doc.setdefault(ref.doc_id, []).append(ref)

  trace: list[TraceStep] = []
  for tree in trees:
    trace.append(
        TraceStep(
            type="read_structure",
            label=f"Read the document structure of '{tree.doc_id}'",
        )
    )
    doc_refs = refs_by_doc.get(tree.doc_id)
    if doc_refs:
      pages = sorted(
          {
              page
              for ref in doc_refs
              for page in range(ref.page_start, ref.page_end + 1)
          }
      )
      trace.append(
          TraceStep(
              type="read_pages",
              label=(
                  f"Read pages {', '.join(map(str, pages))} "
                  f"from '{tree.doc_id}'"
              ),
          )
      )
  return trace


_ROUTER_PROMPT = """You are a document router. Given a question and a list of \
documents (each with an id, sometimes the filename it was uploaded under, and \
a one-sentence description of what the document is), pick the ids of documents \
most likely to contain the answer. A filename that contains the question's \
literal terms is strong evidence on its own.

Return ONLY a JSON object of the form {{"doc_ids": ["id1", "id2"]}}. Include \
every id that is plausibly relevant; when unsure include more rather than fewer.

Question: {query}

Documents:
{catalog}"""

# Total characters of verbatim passage text allowed into the answer prompt.
# Mirrors the budget the caller assembles to, so a misbehaving caller can never
# blow up the prompt.
_PASSAGE_CHAR_BUDGET = 60_000

# Prepended to the answer prompt only when passages were supplied, so a request
# without them produces byte-identical prompt text to before.
_PASSAGE_BLOCK = """Verbatim excerpts from the documents, located by an exact \
lexical search for the query's literal terms and labelled with their document \
and page. These are the source text itself, not summaries: when they answer \
question, ground the answer in them and quote the exact values they contain, \
naming the page. Cite the node_id of the section covering that page.

Excerpts:
{passages}

"""

_ANSWER_PROMPT = """You answer questions strictly from the document sections \
below. Each section lists its doc_id, node_id, title and page range; a document \
may also show the filename it was uploaded under, which is itself evidence when \
the question names a code or identifier. Reason over this structure to find the \
sections that answer the question, then write the answer as well-structured \
Markdown grounded only in them.

Formatting rules for the answer:
- Use Markdown: short headings, **bold** for key terms and UI labels, and \
numbered or bulleted lists for steps or enumerations - not one plain paragraph.
- Cite sparingly, the way a good reference does. Add a citation marker only \
after a claim that genuinely needs grounding - a specific fact, step location, \
rule, or constraint - never after every sentence and never after obvious, \
introductory, or transitional lines.
- Use at most ONE citation marker per claim or step: pick the single most \
relevant section and cite its node_id. Never stack multiple markers on one line.
- Never repeat the same node_id across adjacent claims just to re-cite it; cite \
a given section once, where it is most relevant.
- Aim for only a few well-placed inline markers in a typical answer (a handful), \
not one per bullet.
- Each marker has the exact form [[cite:NODE_ID]] and uses a node_id that \
appears below; never invent one.
- If the sections do not contain the answer, say so plainly.

Return ONLY a JSON object of the form:
{{"answer": "<markdown answer with [[cite:...]] markers>", "references": \
[{{"doc_id": "...", "node_id": "..."}}]}}
The inline markers stay sparse, but references is a separate, COMPLETE list: \
include every section relevant to the answer - each one that supports or informs \
it - not only the few you marked inline. This full list powers a Sources panel, \
so err toward including a relevant section rather than omitting it. Use only the \
doc_id and node_id values that appear below.

{passages}Question: {query}

Sections:
{sections}"""

# Mechanical step, so it runs on the fast auxiliary model, not the reasoning one.
_FOLLOWUP_PROMPT = """Given a question and the document sections below (each \
with a title and page range), generate 2-3 natural follow-up questions the \
reader might ask next - specific and grounded in these sections, ones these \
documents can actually answer, not generic filler.

Return ONLY a JSON object of the form {{"follow_ups": ["...", "..."]}}.

Question: {query}

Sections:
{sections}"""

# Chars of page text fed to the per-document description call. One or two pages
# say what a document is, and this bounds the call on a 227k-char export.
_DESCRIPTION_CHAR_BUDGET = 4_000

_DESCRIBE_PROMPT = """Write ONE sentence describing what this document is, \
specific enough to tell it apart from other documents in the same filing \
system: name its type, what it records, and any form code, product, party or \
identifier it names. Use the document's own words for identifiers - never \
paraphrase a code, lot number or name away. Return only the sentence.

Filename: {title}

First pages:
{text}"""

# Inline citation marker the frontend renders as a clickable chip. Captured
# node_id is validated against the supplied trees before the marker survives.
_CITE_MARKER = re.compile(r"\[\[cite:([^\]]+)\]\]")


class PageIndexClient:
  """Owns PageIndex configuration and (later) its calls."""

  def __init__(self, settings: Settings) -> None:
    self._settings = settings
    self._opt = self._build_opt(settings)
    # Concurrency limiter for in-flight retrieve LLM calls, created lazily and
    # rebound if the running loop changes (TestClient spins a fresh loop per
    # request; production keeps one, so the cap actually bounds load there).
    self._sem: asyncio.Semaphore | None = None
    self._sem_loop: asyncio.AbstractEventLoop | None = None
    # Caps concurrent /index subprocess work. Thread-based (not asyncio): /index
    # is a sync handler on the anyio threadpool, so this blocks a worker thread,
    # never the event loop the async /health + /retrieve run on.
    self._index_sem = threading.BoundedSemaphore(settings.index_max_concurrency)

  @staticmethod
  def _build_opt(settings: Settings):
    """Merge service settings into a PageIndex config object.

    Returns the merged PageIndex ``opt`` when the dependency is available,
    otherwise ``None``. LiteLLM routes to the provider purely from the
    ``model`` string plus that provider's key in the environment (OpenAI
    reads OPENAI_API_KEY).

    Every option this service depends on is pinned here, including the ones that
    happen to match PageIndex's current ``config.yaml``. Anything left out is
    decided by the library's own defaults, so a version bump would silently
    change the shape of every tree the service produces.
    """
    if not PAGEINDEX_AVAILABLE:
      return None
    user_opt = {
        "model": settings.model,
        "retrieve_model": settings.retrieve_model,
        "toc_check_page_num": settings.toc_check_page_num,
        "max_page_num_each_node": settings.max_page_num_each_node,
        "max_token_num_each_node": settings.max_token_num_each_node,
        # References cite node_id, so it must be populated.
        "if_add_node_id": "yes",
        # Off: audited over 171 real cases, the needle was absent from its
        # document's tree in 75.4% of them and 0% of lot numbers, item codes,
        # person names or quantities appeared in any summary - summaries
        # paraphrase away exactly the tokens retrieval needs, at one LLM call
        # per node (1,001 of them on the worst single document).
        "if_add_node_summary": "no",
        # Off: nothing reads node text. It was persisted into the tree and
        # re-sent to /retrieve on every chat turn - a third copy of bytes the
        # caller already stores twice, unread.
        "if_add_node_text": "no",
        # Off deliberately, even though the router now runs on descriptions: the
        # library only honours this flag inside its ``if_add_node_summary ==
        # "yes"`` branch and builds the description out of those summaries,
        # so it is unreachable here and never runs for a document that skips
        # hierarchy inference. ``_describe`` generates it instead.
        "if_add_doc_description": "no",
    }
    return ConfigLoader().load(user_opt)

  def build_tree(self, request: IndexRequest) -> IndexResponse:
    """Build a PageIndex tree for one document.

    Resolves the request's single source, normalizes it to a text-bearing PDF
    (Word -> LibreOffice, unreadable pages -> OCR, everything else untouched),
    hands that to PageIndex, and maps the hierarchy into an ``IndexResponse``.
    When a new PDF is produced (Word/OCR) it rides back in
    ``viewable_pdf_base64`` so the viewer displays the exact pages the tree
    cites, and that same PDF's per-page text rides back in ``pages`` - each page
    carrying how its text was obtained - for the caller's lexical index. Bad
    input yields 422, an un-wired source 501, missing PageIndex/key 503, a
    conversion timeout 504, and a PageIndex failure 502 - always typed, never a
    crash.

    Every document also gets a one-sentence ``description``, which is what
    ``/retrieve`` routes on (see ``_describe``).

    A document that cannot use a hierarchy skips inferring one - detected up
    front as a repetitive log (``_is_repetitive``), or after PageIndex fails to
    infer one (``_structure_or_pages``). Both land on the flat per-page tree.
    """
    # Cheap trust-boundary validation + format detection first (422/501), then
    # the capability gate, so a misconfigured server never spends a LibreOffice
    # or OCR process before failing with 503.
    kind, data, path = self._resolve_input(request)

    if not PAGEINDEX_AVAILABLE:
      raise HTTPException(
          status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
          detail="PageIndex is not available in this deployment.",
      )
    if not self._settings.openai_api_key:
      raise HTTPException(
          status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
          detail="OPENAI_API_KEY is not configured.",
      )

    # Bound concurrent conversions so a burst of Word/OCR jobs can't pin every
    # core/threadpool worker; blocks this thread only, never the event loop.
    with self._index_sem:
      doc, viewable_pdf_base64, pages = self._ingest(
          kind, data, path, request.doc_id
      )

    # A repetitive log has no hierarchy to find, so it never pays for the
    # inference; see ``_is_repetitive``.
    if _is_repetitive(pages):
      logger.info(
          "doc_id=%s reads as a repetitive log over %d pages; indexing flat, "
          "no hierarchy inference.",
          request.doc_id,
          len(pages),
      )
      nodes = _page_nodes(pages)
    else:
      nodes = self._structure_or_pages(doc, pages, request.doc_id)

    return IndexResponse(
        doc_id=request.doc_id,
        title=request.title,
        description=self._describe(pages, request.title),
        nodes=nodes,
        viewable_pdf_base64=viewable_pdf_base64,
        pages=pages,
    )

  def _describe(self, pages: list[PageText], title: str | None) -> str | None:
    """Generate the one-sentence description the router routes on.

    This is what replaced the per-node router catalog: one sentence per document
    instead of one line per node, measured at 172,831 -> 2,681 prompt tokens
    per question over a real customer's 32-document corpus. It runs on the fast
    auxiliary model - the same one that consumes it - because naming what a
    document is, is mechanical.

    It is generated here rather than by PageIndex's ``if_add_doc_description``
    because that flag is unreachable with summaries off and never runs for a
    document that skips hierarchy inference (see ``_build_opt``). Best-effort: a
    failure degrades to ``None``, which the router treats as "always search this
    document", rather than failing an index over one sentence.
    """
    text = "\n".join(page.text for page in pages)[
        :_DESCRIPTION_CHAR_BUDGET
    ].strip()
    if not text:
      return None
    prompt = _DESCRIBE_PROMPT.format(title=title or "(unknown)", text=text)
    try:
      resp = completion(
          model=self._settings.retrieve_aux_model,
          messages=[{"role": "user", "content": prompt}],
          temperature=0,
          timeout=self._settings.llm_timeout_sec,
          num_retries=self._settings.llm_max_retries,
      )
      return (resp.choices[0].message.content or "").strip() or None
    except Exception:  # noqa: BLE001 - never worth failing an index over.
      logger.warning("Description step failed; indexing without a description.")
      return None

  def _structure_or_pages(
      self, doc, pages: list[PageText], doc_id: str
  ) -> list[TreeNode]:
    """Return PageIndex's hierarchy, or the flat page tree when it cannot build.

    PageIndex's structure inference is best-effort and dead-ends on real
    documents: a repetitive form log whose only heading sits on page 1 fails its
    TOC verification outright, and a dense spreadsheet export overruns the
    model's output budget mid-TOC. Both surface here as an exception. Failing
    the request would drop the document out of every downstream search, so
    whenever page text exists the index degrades to ``_page_nodes`` instead -
    a worse tree, but a searchable document. Only with no page text to fall back
    on (no poppler, or a PDF with no extractable words) is there nothing left to
    return, and the typed failure stands: 422 for PageIndex's own
    unreadable-input signal, 502 for anything else.
    """
    try:
      result = pageindex.page_index_main(doc, self._opt)
    except ValueError as exc:  # PageIndex's own "unreadable/unsupported" signal.
      return self._no_structure(
          pages,
          doc_id,
          exc,
          status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
          detail=f"Could not read PDF: {exc}",
      )
    except Exception as exc:  # noqa: BLE001 - any downstream/LLM failure.
      return self._no_structure(
          pages,
          doc_id,
          exc,
          status_code=status.HTTP_502_BAD_GATEWAY,
          detail=f"PageIndex failed to build the tree: {exc}",
      )

    # ValidationError is a ValueError, so this must not sit in the block above:
    # a node PageIndex emitted with a null title or page index is malformed
    # output (502), never an unreadable PDF (422). It also used to escape
    # ``build_tree`` entirely, since only KeyError/TypeError were caught.
    try:
      return [_to_tree_node(node) for node in result["structure"]]
    except (KeyError, TypeError, ValidationError) as exc:
      return self._no_structure(
          pages,
          doc_id,
          exc,
          status_code=status.HTTP_502_BAD_GATEWAY,
          detail=f"Unexpected PageIndex output: {exc}",
      )

  @staticmethod
  def _no_structure(
      pages: list[PageText],
      doc_id: str,
      exc: Exception,
      status_code: int,
      detail: str,
  ) -> list[TreeNode]:
    """Degrade to the flat page tree, or raise the typed failure if we cannot."""
    logger.exception("PageIndex built no structure for doc_id=%s", doc_id)
    if not pages:
      raise HTTPException(status_code=status_code, detail=detail) from exc
    # ponytail: no retry before degrading. PageIndex's failures are only weakly
    # non-deterministic, and one retry doubles the wall clock of every genuinely
    # unstructurable document; add one here if flat trees start showing up for
    # documents that do have a hierarchy.
    logger.warning(
        "Indexing doc_id=%s on a flat %d-page tree: %s", doc_id, len(pages), detail
    )
    return _page_nodes(pages)

  def _resolve_input(self, request: IndexRequest):
    """Validate the request's single source and detect its format.

    Returns ``(kind, data, path)`` where ``kind`` is ``"pdf"`` or ``"docx"``;
    exactly one of ``data`` (decoded bytes) or ``path`` (a filesystem PDF) is
    set. Only cheap checks happen here (base64/magic bytes/file existence) so
    unreadable input fails 422 before any converter runs. ``s3_key`` is 501.
    """
    if request.pdf_base64 is not None:
      return "pdf", self._decode_b64(request.pdf_base64, "pdf_base64"), None

    if request.docx_base64 is not None:
      return "docx", self._decode_b64(request.docx_base64, "docx_base64"), None

    if request.pdf_path is not None:
      path = request.pdf_path
      if not os.path.isfile(path):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="pdf_path does not point to a readable file.",
        )
      with open(path, "rb") as handle:
        _require_pdf(handle.read(len(_PDF_MAGIC)))
      return "pdf", None, path

    # s3_key is modeled in the request but not yet wired: fetching it needs an
    # S3 client plus bucket/credential config the service does not carry.
    # ponytail: return 501 until a caller actually needs it; then add boto3 +
    # a bucket setting and download to BytesIO here.
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="s3_key source is not wired yet; supply pdf_base64 or pdf_path.",
    )

  @staticmethod
  def _decode_b64(encoded: str, field: str) -> bytes:
    """Decode a strict-base64 field, raising 422 on invalid input."""
    try:
      return base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
      raise HTTPException(
          status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
          detail=f"{field} is not valid base64.",
      ) from exc

  def _ingest(self, kind: str, data, path, doc_id: str):
    """Normalize a source to a text-bearing PDF and extract its page text.

    Returns ``(doc, viewable_pdf_base64, pages)``: ``doc`` is a ``BytesIO`` (or
    the original path, for a PDF that needed no work) that PageIndex accepts,
    ``viewable_pdf_base64`` is the produced PDF's base64 - set only when a new
    artifact was made (Word conversion or OCR), ``None`` for a PDF the caller
    already holds - and ``pages`` is that same PDF's text page by page, each
    carrying the provenance of how it was obtained.

    Page text and the OCR decision are made together because they are the same
    decision: the extracted text *is* the detector. A page with no readable
    words but ink on the paper is the last structural recall hole - invisible to
    every search, no matter how good retrieval gets - and it is a page-level
    fact, so only those pages are sent to OCR (see ``convert.classify_pages``).

    Conversion failures surface as typed 422/503/504. An OCR failure does not:
    losing the whole document to one unreadable page is worse than indexing it
    with that page flagged (see ``_mark_ocr_failure``).
    """
    timeout = self._settings.convert_timeout_sec
    produced: bytes | None = None
    if kind == "docx":
      data = convert.docx_to_pdf(data, timeout)
      _require_pdf(data)  # Guard against a converter emitting non-PDF.
      produced, path = data, None
    else:
      if data is None:  # pdf_path: read once, it is also the OCR input.
        with open(path, "rb") as handle:
          data = handle.read()
      _require_pdf(data)

    texts = convert.pdf_page_texts(data, timeout)
    sources = convert.classify_pages(data, texts, timeout)
    wanted = [
        page_no
        for page_no, source in enumerate(sources, start=1)
        if source == convert.PAGE_NEEDS_OCR
    ]
    if wanted:
      logger.info(
          "doc_id=%s has %d of %d pages with ink but no text; OCR'ing those "
          "pages only: %s",
          doc_id,
          len(wanted),
          len(texts),
          wanted,
      )
      try:
        ocr_bytes = convert.ocr_pdf(
            data, self._settings.ocr_timeout_sec, wanted
        )
        _require_pdf(ocr_bytes)
      except HTTPException as exc:
        _mark_ocr_failure(sources, wanted, texts, doc_id, exc)
      else:
        data, produced, path = ocr_bytes, ocr_bytes, None
        texts = convert.pdf_page_texts(data, timeout)
        sources = _relabel_after_ocr(texts, sources, wanted, doc_id)

    pages = [
        PageText(page_no=page_no, text=text, source=source)
        for page_no, (text, source) in enumerate(
            zip(texts, sources), start=1
        )
    ]
    return (
        (path if path is not None else BytesIO(data)),
        base64.b64encode(produced).decode() if produced is not None else None,
        pages,
    )

  def _slot_semaphore(self) -> asyncio.Semaphore:
    """Return the concurrency limiter bound to the current running loop.

    Lazily created and rebound when the loop changes, so the same client works
    under TestClient (a fresh loop per request) and in production (one loop, so
    the semaphore persists and actually caps concurrent in-flight LLM calls).
    """
    loop = asyncio.get_running_loop()
    if self._sem is None or self._sem_loop is not loop:
      self._sem = asyncio.Semaphore(self._settings.retrieve_max_concurrency)
      self._sem_loop = loop
    return self._sem

  def readiness(self) -> tuple[bool, str]:
    """Report capacity to serve retrieve traffic - readiness, not liveness.

    Ready means the deployment is configured (PageIndex + key) and not fully
    saturated (a retrieve slot is free). A saturated node reports not-ready so
    the load balancer sheds traffic, while liveness (``/health``) still says the
    process is alive so it is not killed. Cheap and non-blocking: it only reads
    settings and the limiter's state, never the LLM.
    """
    if not PAGEINDEX_AVAILABLE:
      return False, "PageIndex is not available in this deployment."
    if not self._settings.openai_api_key:
      return False, "OPENAI_API_KEY is not configured."
    if self._sem is not None and self._sem.locked():
      return False, "Retrieval is at capacity."
    return True, "ok"

  async def _llm_acomplete(self, model: str, prompt: str) -> str:
    """Run one retrieve-path LLM call: bounded concurrency, timeout, retries.

    Drives litellm ``acompletion`` directly so a slow OpenAI socket parks on the
    event loop rather than pinning an anyio worker thread. A semaphore caps
    in-flight calls - if no slot frees within the timeout the request fast-fails
    503 instead of unbounded-queueing. An outer ``wait_for`` guarantees a stuck
    completion can't pin the request (504), while litellm's ``num_retries``
    retries transient errors with backoff inside that budget. HTTPExceptions
    raised here are typed and meant to propagate; callers must not mask them.
    """
    timeout = self._settings.llm_timeout_sec
    sem = self._slot_semaphore()
    try:
      await asyncio.wait_for(sem.acquire(), timeout=timeout)
    except asyncio.TimeoutError as exc:
      # Fast-fail with Retry-After instead of unbounded-queueing (no OOM).
      raise HTTPException(
          status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
          detail="Retrieval is at capacity; please retry shortly.",
          headers={"Retry-After": "1"},
      ) from exc
    try:
      resp = await asyncio.wait_for(
          acompletion(
              model=model,
              messages=[{"role": "user", "content": prompt}],
              temperature=0,
              timeout=timeout,
              num_retries=self._settings.llm_max_retries,
          ),
          timeout=timeout,
      )
    except asyncio.TimeoutError as exc:
      raise HTTPException(
          status_code=status.HTTP_504_GATEWAY_TIMEOUT,
          detail="Retrieval timed out waiting for the language model.",
      ) from exc
    finally:
      sem.release()
    return resp.choices[0].message.content

  async def retrieve(self, request: RetrieveRequest) -> RetrieveResponse:
    """Answer a query grounded in the supplied document trees.

    Async so one process holds many concurrent OpenAI waits on the event loop
    (the path is network-I/O-bound, not CPU-bound). LLM steps over the
    *supplied* trees (never re-indexing): a router picks the candidate docs from
    one description per document, then a reasoning search over those docs'
    structure produces the answer plus the node_ids it used, which map back to
    real tree nodes as references. The router and the follow-up questions run on
    the fast auxiliary model (``retrieve_aux_model``); only the answer uses the
    reasoning model (``retrieve_model``). The answer and follow-up calls run
    concurrently, so splitting the mechanical steps onto a fast model cuts a
    typical retrieve ~3x without adding a roundtrip.

    Query/tree presence is enforced by the request model (422). Missing
    PageIndex/key yields 503, at-capacity 503, an LLM timeout 504, an LLM
    failure 502 - always typed, never a crash.

    ``request.params`` knobs (temperature, max_output_tokens) are not threaded
    through ``_llm_acomplete``, which fixes temperature=0 and caps nothing.
    ponytail: thread params into the ``acompletion`` call if per-request tuning
    is ever needed; today the defaults are fine for a reasoning model.
    """
    # No indexed content anywhere -> nothing to ground an answer in. This is a
    # deterministic, key-free answer, so short-circuit before the LLM gate.
    # Passages are content in their own right, so their presence overrides it.
    if not any(tree.nodes for tree in request.trees) and not request.passages:
      return RetrieveResponse(
          answer="The supplied documents contain no indexed sections to search.",
          references=[],
      )

    if not PAGEINDEX_AVAILABLE:
      raise HTTPException(
          status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
          detail="PageIndex is not available in this deployment.",
      )
    if not self._settings.openai_api_key:
      raise HTTPException(
          status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
          detail="OPENAI_API_KEY is not configured.",
      )

    selected = await self._route(request.query, request.trees)
    selected = _force_include(request.trees, selected, request.passages)
    # The slow reasoning answer and the fast, mechanical follow-ups run
    # concurrently, so the aux call adds no wall-clock (it finishes well before
    # the answer). Only ``_answer`` can raise; ``_follow_ups`` always degrades to
    # [], so a gather failure is genuinely the answer step's, and propagates.
    response, follow_ups = await asyncio.gather(
        self._answer(request.query, selected, request.passages),
        self._follow_ups(request.query, selected),
    )
    response.follow_ups = follow_ups
    return response

  async def _follow_ups(
      self, query: str, trees: list[DocumentTree]
  ) -> list[str]:
    """Generate 2-3 grounded follow-up questions on the fast auxiliary model.

    Mechanical, so it uses ``retrieve_aux_model`` rather than the reasoning
    model. Best-effort: any failure (LLM error, at-capacity, timeout, unparseable
    output, or a malformed field) degrades to ``[]`` and never breaks the answer.
    """
    prompt = _FOLLOWUP_PROMPT.format(
        query=query, sections=_render_sections(trees)
    )
    try:
      raw = await self._llm_acomplete(self._settings.retrieve_aux_model, prompt)
      parsed = _parse_json(raw)
    except Exception:  # noqa: BLE001 - follow-ups are best-effort; never fatal.
      logger.warning("Follow-up step failed; returning no follow-ups.")
      return []
    raw_follow_ups = parsed.get("follow_ups")
    if not isinstance(raw_follow_ups, list):
      return []
    return [
        q.strip()
        for q in raw_follow_ups
        if isinstance(q, str) and q.strip()
    ][:3]

  async def _route(
      self, query: str, trees: list[DocumentTree]
  ) -> list[DocumentTree]:
    """Pick the candidate docs most relevant to the query.

    A single tree needs no routing. For several, the LLM selects a subset from
    each document's filename and one-sentence description; a routing hiccup (LLM
    error, unparseable output, or an empty/unknown selection) falls back to
    searching all trees rather than failing the request - the answer step still
    grounds the result.

    A document indexed before descriptions existed has nothing to route on, so
    it is always selected rather than guessed away. If no supplied tree carries
    a description there is no catalog at all, and routing is skipped entirely -
    no LLM call for a prompt that would say nothing.
    """
    if len(trees) == 1:
      return trees

    catalog = _render_catalog(trees)
    undescribed = {tree.doc_id for tree in trees if not tree.description}
    if not catalog:
      return trees

    prompt = _ROUTER_PROMPT.format(query=query, catalog=catalog)
    try:
      raw = await self._llm_acomplete(self._settings.retrieve_aux_model, prompt)
      parsed = _parse_json(raw)
      wanted = {str(doc_id) for doc_id in parsed.get("doc_ids", [])}
    except Exception:  # noqa: BLE001 - routing is best-effort; fall back to all.
      logger.warning("Router step failed; searching all supplied trees.")
      return trees

    wanted |= undescribed
    picked = [tree for tree in trees if tree.doc_id in wanted]
    return picked or trees

  async def _answer(
      self,
      query: str,
      trees: list[DocumentTree],
      passages: list[Passage] | None = None,
  ) -> RetrieveResponse:
    """Reason over the selected trees' structure to answer and cite nodes.

    Structure alone (title, page range) can never answer a field-level
    question, so when ``passages`` are supplied their verbatim text leads the
    prompt and the model is told to ground in it; the structural section lines
    still follow, and citation handling below is unchanged either way.

    Inline markers and ``references`` are decoupled: inline ``[[cite:NODE_ID]]``
    markers are the sparse, curated few (one per claim), while ``references`` is
    the full set of relevant sources that powers the Sources panel. ``references``
    is the union of the model's ``references`` list and every inline node,
    reconciled against the supplied trees - so an inline marker for a real node
    is promoted into ``references`` even if the model omitted it there. A marker
    for an unknown node is stripped from the answer, and repeated markers for an
    already-cited node are dropped too, so inline citations stay sparse even if
    the model over-cites (this trims only the answer text, never ``references``).
    References always point at genuine tree nodes with their true page ranges.
    """
    rendered = _render_passages(passages or [], trees)
    prompt = _ANSWER_PROMPT.format(
        query=query,
        sections=_render_sections(trees),
        passages=_PASSAGE_BLOCK.format(passages=rendered) if rendered else "",
    )
    try:
      raw = await self._llm_acomplete(self._settings.retrieve_model, prompt)
    except HTTPException:
      raise  # Typed timeout/at-capacity errors must reach the client verbatim.
    except Exception as exc:  # noqa: BLE001 - any LLM/downstream failure.
      logger.exception("Retrieval reasoning step failed.")
      raise HTTPException(
          status_code=status.HTTP_502_BAD_GATEWAY,
          detail=f"Retrieval reasoning step failed: {exc}",
      ) from exc
    try:
      parsed = _parse_json(raw)
    except json.JSONDecodeError as exc:
      raise HTTPException(
          status_code=status.HTTP_502_BAD_GATEWAY,
          detail=f"Retrieval model returned unparseable output: {exc}",
      ) from exc

    index = {
        (tree.doc_id, node.node_id): node
        for tree in trees
        for node in _iter_nodes(tree.nodes)
    }
    # Inline markers carry only node_id; resolve to a real (doc_id, node) so a
    # cited marker can be promoted into references. First doc wins on the rare
    # cross-doc node_id collision.
    by_node_id = {}
    for tree in trees:
      for node in _iter_nodes(tree.nodes):
        by_node_id.setdefault(node.node_id, (tree.doc_id, node))

    references = []
    seen = set()

    def add_ref(doc_id: str, node: TreeNode) -> None:
      key = (doc_id, node.node_id)
      if key in seen:
        return
      seen.add(key)
      references.append(
          Reference(
              doc_id=doc_id,
              node_id=node.node_id,
              page_start=node.start_index,
              page_end=node.end_index,
              snippet=node.summary or node.title,
          )
      )

    for ref in parsed.get("references") or []:
      if not isinstance(ref, dict):
        continue
      node = index.get((str(ref.get("doc_id")), str(ref.get("node_id"))))
      if node is not None:  # Drop hallucinated citations.
        add_ref(str(ref.get("doc_id")), node)

    inline_seen = set()

    def keep_marker(match: "re.Match[str]") -> str:
      node_id = match.group(1).strip()
      resolved = by_node_id.get(node_id)
      if resolved is None:
        return ""  # Marker for an unknown node -> strip it from the answer.
      # Cite a given source once: drop any repeat of a node already cited
      # inline, so over-eager same-page citation collapses to one marker.
      if node_id in inline_seen:
        return ""
      inline_seen.add(node_id)
      add_ref(resolved[0], resolved[1])  # Every cited node is a reference.
      return match.group(0)

    answer = _CITE_MARKER.sub(keep_marker, str(parsed.get("answer") or ""))

    # Trace is a deterministic reconstruction; guard it so a surprise never
    # breaks a valid answer.
    try:
      trace = _build_trace(trees, references)
    except Exception:  # noqa: BLE001 - trace is best-effort, never fatal.
      logger.warning("Trace reconstruction failed; returning empty trace.")
      trace = []

    # follow_ups are attached by ``retrieve`` from the separate aux-model call.
    return RetrieveResponse(
        answer=answer,
        references=references,
        trace=trace,
    )
