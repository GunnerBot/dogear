#!/usr/bin/env bash
#
# Regenerate tests/data/stray_page_number_scan.pdf with headless Chrome.
#
# The fixture is a two-page PDF: page 1 an ordinary text page, page 2 a 200 dpi
# image-only render of a form whose only real text is the page number. That
# shape is the bug it pins - six characters used to be enough to shield a
# scanned page from OCR - so it is built rather than committed as an opaque
# binary nobody can regenerate.
#
# Nothing in it is real: the company, the form number, the lot and the item
# code are synthetic, because this repository is public.
#
# Usage: apps/engine/tests/data/src/build.sh
set -euo pipefail

readonly src_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly out_dir="$(dirname "${src_dir}")"

chrome=""
for candidate in \
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  "/Applications/Chromium.app/Contents/MacOS/Chromium" \
  "$(command -v google-chrome || true)" \
  "$(command -v chromium || true)"; do
  if [[ -x "${candidate}" ]]; then
    chrome="${candidate}"
    break
  fi
done

if [[ -z "${chrome}" ]]; then
  echo "No Chrome or Chromium found; cannot print the fixture." >&2
  exit 1
fi

if ! command -v pdftoppm >/dev/null; then
  echo "No pdftoppm (poppler); cannot rasterise the scanned page." >&2
  exit 1
fi

print_pdf() {
  local html="$1" pdf="$2"
  "${chrome}" \
    --headless=new \
    --disable-gpu \
    --no-sandbox \
    --no-pdf-header-footer \
    --allow-file-access-from-files \
    --virtual-time-budget=6000 \
    --print-to-pdf="${pdf}" \
    "file://${src_dir}/${html}" 2>/dev/null
}

readonly work="$(mktemp -d)"
trap 'rm -rf "${work}" "${src_dir}/page2-1.jpg"' EXIT

# The scanned page: print it, then rasterise it to a grayscale 200 dpi JPEG so
# the PDF that embeds it carries pixels and no text.
print_pdf scan-page.html "${work}/scan-page.pdf"
pdftoppm -jpeg -gray -r 200 "${work}/scan-page.pdf" "${src_dir}/page2"

print_pdf fixture.html "${out_dir}/stray_page_number_scan.pdf"
echo "wrote $(basename "${out_dir}")/stray_page_number_scan.pdf"
