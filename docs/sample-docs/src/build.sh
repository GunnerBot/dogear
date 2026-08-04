#!/usr/bin/env bash
#
# Regenerate the sample PDFs from their HTML sources with headless Chrome.
#
# The committed PDFs in ../ are the output of this script, so the sample corpus
# is reproducible rather than a set of opaque binaries.
#
# Usage: docs/sample-docs/src/build.sh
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
  echo "No Chrome or Chromium found; cannot print the sample PDFs." >&2
  exit 1
fi

# html source -> output pdf filename. The output names look like real controlled
# documents on purpose: a filename is evidence too, and retrieval searches it.
render() {
  local html="$1" pdf="$2"
  "${chrome}" \
    --headless=new \
    --disable-gpu \
    --no-sandbox \
    --no-pdf-header-footer \
    --virtual-time-budget=6000 \
    --print-to-pdf="${out_dir}/${pdf}" \
    "file://${src_dir}/${html}" 2>/dev/null
  echo "wrote ${pdf}"
}

render eqp-101-f2-preventive-maintenance-schedule.html \
  "EQP-101-F2 REV.01 Master Equipment Preventive Maintenance Schedule.pdf"
render eqp-207-ph-meter.html "EQP-207 REV.0 pH Meter.pdf"
render eqp-204-jacketed-kettle.html "EQP-204 REV.0 Jacketed Kettle.pdf"
render rcv-301-f1-raw-material-receiving-log.html \
  "RCV-301-F1 REV.0 Raw Material Receiving Log.pdf"
