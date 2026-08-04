"""External document-conversion glue for /index ingestion.

The viewer is PDF.js, so every source must reach it as a text-bearing PDF that
PageIndex can index and the viewer can display and highlight. This module owns
the normalization:

* Word (.docx) -> PDF via LibreOffice headless (``libreoffice``/``soffice``).
* Any indexed PDF -> its text extracted page by page (``pdftotext``), which is
  what the caller's vectorless lexical search runs over.
* Any page of that PDF whose text is missing but whose paper is not empty ->
  OCR'd on its own via ``ocrmypdf --pages`` (Tesseract). Detection is per page,
  not per document: a mostly-text PDF with three scanned pages in the middle is
  the common case, and OCR'ing the whole document for those three both costs
  time and can degrade the pages that were already fine.

Only the CLIs are used - no extra Python dependency - so the service still
imports and runs without any of them installed; the tools are needed only when
a request actually hits the Word or OCR path. Every tool runs under a
wall-clock timeout and every failure is a typed ``HTTPException`` (422 for
corrupt/unsupported input, 503 when the tool is absent, 504 on timeout), so bad
or slow input degrades cleanly instead of crashing the worker.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from fastapi import HTTPException, status

logger = logging.getLogger(__name__)

# ZIP local-file-header magic. A .docx is a ZIP container, so this is the cheap
# trust-boundary check before we spend a LibreOffice process on it.
_DOCX_MAGIC = b"PK\x03\x04"

# Per-page provenance, recorded on every extracted page so a bad result is
# diagnosable and a corpus can be re-processed deliberately. ``PAGE_NEEDS_OCR``
# is internal to ``classify_pages`` and never reaches a response.
PAGE_TEXT_LAYER = "pdftotext"
PAGE_OCR = "ocr"
PAGE_OCR_EMPTY = "ocr_empty"
PAGE_BLANK = "blank"
PAGE_OCR_UNAVAILABLE = "ocr_unavailable"
PAGE_OCR_FAILED = "ocr_failed"
PAGE_NEEDS_OCR = "needs_ocr"

# Stripped characters a page must yield before its text layer is believed. An
# image-only page yields exactly 0 (measured: 27 of 27 real corpus pages
# re-rendered as scans extracted to 0 chars), so this only has to sit under the
# thinnest page that genuinely carries words - 33 chars on the real corpus.
_MIN_PAGE_TEXT_CHARS = 16

# The ink probe: a page's text is missing, so render it and ask whether there
# was anything on the paper to miss. Character count cannot answer that - a real
# form page legitimately carries a single short line, and page area does not
# separate the two either (over a real customer's 151-page corpus, honest pages run
# 1.37 chars/in^2 while the one page hiding content runs 3.69). Marks on the
# page do: the corpus' one genuinely blank page renders 0.000% dark pixels,
# while every page carrying content renders >= 1.45%, and the thinnest real page
# in the corpus - a single 33-character sentence - still renders 0.169%. The
# threshold sits an order of magnitude under that, at ~117 dark pixels on a
# letter page: below that there is nothing a search could match anyway.
# 50 dpi keeps the probe at ~27 ms/page, and it only runs on pages that already
# failed the text test.
_INK_DPI = 50
_INK_DARK_LEVEL = 240
_MIN_INK_FRACTION = 0.0005

# Maps a grayscale byte to 1 when it is darker than near-white, so counting ink
# is one C-level ``translate`` + ``count`` rather than a Python loop over ~234k
# pixels.
_INK_MASK = bytes(1 if level < _INK_DARK_LEVEL else 0 for level in range(256))

# Header of the binary grayscale PGM ``pdftoppm`` writes: "P5 <w> <h> <max>"
# followed by exactly one whitespace byte, then the pixels.
_PGM_HEADER = re.compile(rb"P5\s+(\d+)\s+(\d+)\s+\d+\s")

# How the pages picked by ``classify_pages`` are OCR'd. Every flag was measured
# on 12-13 real corpus pages re-rendered as scans, scored per page against that
# page's own true text: mean word recall, and how many of the 47 identifiers on
# those pages (lot numbers, form codes, part numbers - what this product exists
# to find) came back exactly.
#
# ``--force-ocr``, and NOT ``--skip-text``: the trigger and the treatment have
#   to agree on what unreadable means. ``--skip-text`` skips "any page that
#   already contains text", but a page qualifies for OCR here at *under 16*
#   characters - so a scan carrying a stray page number, a header fragment, or
#   prior OCR noise was selected by ``--pages`` and then silently declined,
#   exit 0, page still unreadable (measured: a 6-character scanned page stayed
#   at 6 characters; the same page under ``--force-ocr`` yields 459). The old
#   validation missed it because its test pages were pure images with exactly
#   zero characters, and zero-character pages are not skipped. Rasterizing is
#   safe precisely because these pages were judged unreadable: the at most 15
#   characters it discards are read back off the raster anyway. It also removes
#   the failure mode where a page is recorded ``PAGE_OCR`` although nothing ran
#   - ``--force-ocr`` has no skip path, so the provenance cannot lie.
# ``--oversample 300``: without it ocrmypdf rasterizes at the page's own image
#   resolution, and Tesseract is tuned for ~300 dpi. At 150 dpi identifiers go
#   27/47 -> 41/47 and mean word recall +0.063; at 200 dpi 34/47 -> 42/47 with
#   word recall flat. The gain concentrates where it matters: a dense
#   small-print form goes 0.018 -> 0.776 word recall at 150 dpi, i.e. from lost
#   to searchable. At >= 300 dpi it is a no-op, as a floor should be.
#   Not free everywhere: at 96 dpi identifiers drop 28/47 -> 22/47 (upscaling
#   that far invents strokes rather than resolving them), and one landscape
#   maintenance log at 200 dpi lost 0.953 -> 0.752 word recall. Sub-100-dpi
#   scans are rare and poor either way, and separating those cases would mean
#   reading per-page image resolution - a new PDF dependency to dodge a loss
#   smaller than the win. Revisit if real 96 dpi scans show up.
# ``--deskew``: neutral on straight pages (0.794 -> 0.792 word recall, 42/47
#   identifiers either way) and decisive on the crooked ones a sheet feeder
#   produces - at 3 degrees of skew, 0.605 -> 0.652 and 25/47 -> 37/47.
#   Costs ~0.5s/page.
# ``--rotate-pages``: uses the installed ``osd`` data on a page fed in sideways
#   or upside down, where OCR otherwise returns nothing at all: 0.017 -> 0.271
#   word recall and 0/47 -> 15/47 identifiers at 90 degrees, 0.038 -> 0.230 and
#   0/47 -> 12/47 at 180. No measurable change on upright pages.
#   Costs ~0.5s/page.
#
# Deliberately absent: ``--clean`` (unpaper). On speckled photocopy-grade scans
# it moved word F1 by +0.004 at heavy noise and +0.004 at light noise - inside
# the noise - while costing +50% wall clock and a package the image does not
# ship. ``--image-dpi`` does not apply: ocrmypdf honours it only when the input
# is an image file, and every input here is already a PDF.
#
# Language is whatever Tesseract defaults to, which is ``eng``, and the image
# installs only ``eng`` and ``osd``. A scanned page in any other language will
# come back as garbage, silently - no error, just wrong words. That is a real
# limitation of the current image, not a decision made here: fixing it means
# shipping more ``tesseract-ocr-*`` packages and choosing a language per
# document, which nothing in the request contract carries today.
_OCR_OVERSAMPLE_DPI = 300
_OCR_FLAGS = (
    "--force-ocr",
    "--oversample",
    str(_OCR_OVERSAMPLE_DPI),
    "--deskew",
    "--rotate-pages",
    "--output-type",
    "pdf",
    "--quiet",
)


def _resolve(*names: str) -> str | None:
  """Return the path of the first CLI in ``names`` found on PATH, else None."""
  for name in names:
    found = shutil.which(name)
    if found:
      return found
  return None


def _run(cmd: list[str], timeout: int, data: bytes | None = None) -> bytes:
  """Run an external converter, returning stdout bytes.

  Args:
    cmd: Argv, with ``cmd[0]`` an already-resolved executable path.
    timeout: Wall-clock ceiling in seconds.
    data: Optional bytes to feed on stdin.

  Returns:
    The process stdout.

  Raises:
    HTTPException: 504 on timeout, 503 if the process could not be spawned at
      all, 422 on a non-zero exit (treated as bad input). A missing executable
      is the caller's responsibility to check.
  """
  try:
    proc = subprocess.run(
        cmd,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
  except subprocess.TimeoutExpired as exc:
    raise HTTPException(
        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        detail=f"Conversion exceeded the {timeout}s time budget.",
    ) from exc
  except OSError as exc:
    # The fork itself failed - EAGAIN out of process slots, EMFILE out of file
    # descriptors, the binary yanked from under us. Under a burst of concurrent
    # ingests this is the one way an external call fails before it starts, and
    # it is retryable, not a bad document.
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=f"Could not start the conversion process: {exc}",
        headers={"Retry-After": "5"},
    ) from exc

  if proc.returncode != 0:
    detail = proc.stderr.decode("utf-8", "replace").strip()
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=f"Conversion failed: {detail or 'unknown error'}",
    )
  return proc.stdout


def docx_to_pdf(data: bytes, timeout: int) -> bytes:
  """Convert Word (.docx) bytes to PDF bytes via LibreOffice headless.

  LibreOffice only converts file-to-file, so the bytes round-trip through a
  private temp dir; ``-env:UserInstallation`` gives each call an isolated
  profile so concurrent conversions never contend on a shared profile lock.

  Raises:
    HTTPException: 422 if the bytes are not a .docx or LibreOffice produced no
      output, 503 if LibreOffice is not installed, 504 on timeout.
  """
  if not data.startswith(_DOCX_MAGIC):
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Input does not look like a .docx (missing ZIP header).",
    )
  binary = _resolve("libreoffice", "soffice")
  if binary is None:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="LibreOffice is not available for Word conversion.",
    )

  with tempfile.TemporaryDirectory() as tmp:
    tmp_dir = Path(tmp)
    src = tmp_dir / "input.docx"
    src.write_bytes(data)
    _run(
        [
            binary,
            f"-env:UserInstallation=file://{tmp_dir / 'profile'}",
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(tmp_dir),
            str(src),
        ],
        timeout=timeout,
    )
    out = tmp_dir / "input.pdf"
    if not out.is_file() or out.stat().st_size == 0:
      raise HTTPException(
          status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
          detail="LibreOffice produced no PDF from the Word document.",
      )
    return out.read_bytes()


def _pgm_ink_fraction(pgm: bytes) -> float | None:
  """Return the fraction of a binary P5 PGM's pixels that are not near-white."""
  header = _PGM_HEADER.match(pgm)
  if header is None:
    return None
  total = int(header.group(1)) * int(header.group(2))
  if total <= 0:
    return None
  pixels = pgm[header.end():header.end() + total]
  return pixels.translate(_INK_MASK).count(1) / total


def page_ink_fraction(data: bytes, page: int, timeout: int) -> float | None:
  """Return how much of one page carries any mark at all, or None if unknown.

  Renders that page alone to a low-resolution grayscale image with ``pdftoppm``
  and counts the pixels that are not near-white. This is the signal that tells
  a page which is *supposed* to be empty apart from one whose content the text
  layer cannot see - the distinction that decides whether OCR is money well
  spent or burned on every reindex forever.

  Returns ``None`` when poppler is absent or the render fails; callers must read
  that as "unknown", never as "blank", and keep the page in the OCR set.
  """
  binary = _resolve("pdftoppm")
  if binary is None:
    logger.warning("pdftoppm not found; cannot tell a blank page from a scan.")
    return None
  try:
    pgm = _run(
        [
            binary,
            "-gray",
            "-r",
            str(_INK_DPI),
            "-f",
            str(page),
            "-l",
            str(page),
            "-",
        ],
        timeout=timeout,
        data=data,
    )
  except HTTPException:
    logger.warning("Could not render page %d to measure its ink.", page)
    return None
  return _pgm_ink_fraction(pgm)


def classify_pages(data: bytes, texts: list[str], timeout: int) -> list[str]:
  """Label each page readable, genuinely blank, or in need of OCR.

  Returns one label per entry of ``texts``, in page order: ``PAGE_TEXT_LAYER``
  when the page's own text is believable, ``PAGE_BLANK`` when the page has
  neither text nor ink and is therefore correctly empty, and
  ``PAGE_NEEDS_OCR`` when the page carries marks whose words never reached the
  text layer - a scan, a figure of text, or a failed extraction.

  The ink probe only runs on pages that already failed the text test, so a
  document of ordinary text pages pays nothing for it.
  """
  labels = []
  for page_no, text in enumerate(texts, start=1):
    if len(text.strip()) >= _MIN_PAGE_TEXT_CHARS:
      labels.append(PAGE_TEXT_LAYER)
      continue
    ink = page_ink_fraction(data, page_no, timeout)
    if ink is not None and ink < _MIN_INK_FRACTION:
      labels.append(PAGE_BLANK)
    else:
      labels.append(PAGE_NEEDS_OCR)
  return labels


def pdf_page_texts(data: bytes, timeout: int) -> list[str]:
  """Extract a PDF's text page by page, in page order.

  Mechanical extraction only - no LLM. ``pdftotext`` separates pages with a
  form feed, so splitting on it yields one entry per page (blank pages included)
  and the list index maps straight onto a 1-based page number.

  Returns an empty list when poppler is absent or cannot read the file:
  per-page text is an enrichment, so a missing tool degrades indexing to its
  previous behaviour rather than failing the request.
  """
  binary = _resolve("pdftotext")
  if binary is None:
    logger.warning("pdftotext not found; returning no per-page text.")
    return []
  try:
    out = _run([binary, "-", "-"], timeout=timeout, data=data)
  except HTTPException:
    logger.warning("Per-page text extraction failed; returning no page text.")
    return []

  pages = out.decode("utf-8", "replace").split("\f")
  # pdftotext writes a form feed after the last page too, leaving a trailing
  # empty element; drop it so the page count is exact.
  if pages and not pages[-1].strip():
    pages.pop()
  return pages


def ocr_pdf(data: bytes, timeout: int, pages: list[int]) -> bytes:
  """Add a searchable text layer to a PDF's unreadable pages via ocrmypdf.

  Args:
    data: The PDF bytes.
    timeout: Wall-clock ceiling in seconds for the whole OCR run.
    pages: The 1-based page numbers to OCR - the pages ``classify_pages``
      called ``PAGE_NEEDS_OCR``, and nothing else. Required and non-empty:
      ``--force-ocr`` rasterizes whatever it is pointed at, so an unrestricted
      run would flatten every page that reads perfectly well today.

  Raises:
    HTTPException: 422 if OCR could not process the PDF, 503 if ocrmypdf is not
      installed, 504 on timeout.
  """
  binary = _resolve("ocrmypdf")
  if binary is None:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="ocrmypdf is not available for scanned-PDF OCR.",
    )
  return _run(
      [
          binary,
          *_OCR_FLAGS,
          "--pages",
          ",".join(str(page) for page in pages),
          "-",
          "-",
      ],
      timeout=timeout,
      data=data,
  )
