#!/usr/bin/env bash
#
# Regenerate the hand-drawn architecture diagrams with headless Chrome.
#
# The committed PNGs in ../img/ are the output of this script, so the diagrams
# are reproducible rather than a set of opaque binaries. The drawing is done by
# rough.js (vendored, MIT) into an SVG, screenshotted at 2x - that is what
# keeps the strokes crisp at GitHub's ~900px content width.
#
# Two things must stay in sync by hand: the sizes below and the `w`/`h` of the
# matching scene in scenes.js. A mismatch shows up immediately as a clipped or
# padded PNG, which is why they are not worth a build-time dependency on node.
#
# Panel titles carry the emoji the mermaid source carries. They come from the
# build machine's emoji font; on a box with none they render as tofu.
#
# Usage: docs/diagrams/build.sh
set -euo pipefail

readonly src_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly out_dir="$(cd "${src_dir}/../img" && pwd)"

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
  echo "No Chrome or Chromium found; cannot render the diagrams." >&2
  exit 1
fi

# scene name -> css pixel size, one per entry in scenes.js.
readonly scenes=(
  "readme 940 928"
  "archIngest 940 690"
  "archQuery 940 538"
)

# scene -> output basename in ../img/, one PNG per theme.
name_of() {
  case "$1" in
    readme) echo "flow" ;;
    archIngest) echo "architecture-ingest" ;;
    archQuery) echo "architecture-query" ;;
    *) echo "unknown scene: $1" >&2 && exit 1 ;;
  esac
}

# --allow-file-access-from-files: the page loads its font over file://, which
# Chrome otherwise treats as a cross-origin fetch and drops back to Times.
#
# `--headless=new --screenshot` writes the PNG and then, on some builds, never
# exits - so the run is backgrounded and reaped once the file has stopped
# growing, rather than waited on.
render() {
  local scene="$1" width="$2" height="$3" theme="$4" out="$5"
  local target="${out_dir}/${out}"
  local tmp_profile
  tmp_profile="$(mktemp -d)"
  rm -f "${target}"
  "${chrome}" \
    --headless=new \
    --disable-gpu \
    --no-sandbox \
    --hide-scrollbars \
    --allow-file-access-from-files \
    --force-device-scale-factor=2 \
    --user-data-dir="${tmp_profile}" \
    --window-size="${width},${height}" \
    --virtual-time-budget=8000 \
    --screenshot="${target}" \
    "file://${src_dir}/diagram.html?scene=${scene}&theme=${theme}" \
    >/dev/null 2>&1 &
  local pid=$!

  local size=0 previous=-1 waited=0
  while ((waited < 120)); do
    sleep 0.5
    waited=$((waited + 1))
    [[ -s "${target}" ]] || continue
    size="$(wc -c <"${target}")"
    [[ "${size}" == "${previous}" ]] && break
    previous="${size}"
  done
  kill "${pid}" 2>/dev/null || true
  wait "${pid}" 2>/dev/null || true
  rm -rf "${tmp_profile}"

  if [[ ! -s "${target}" ]]; then
    echo "Chrome produced no ${out}." >&2
    exit 1
  fi
  echo "wrote img/${out} ($((width * 2))x$((height * 2)))"
}

for entry in "${scenes[@]}"; do
  read -r scene width height <<<"${entry}"
  base="$(name_of "${scene}")"
  for theme in light dark; do
    render "${scene}" "${width}" "${height}" "${theme}" "${base}-${theme}.png"
  done
done
