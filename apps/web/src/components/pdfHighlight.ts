/**
 * Locate a cited passage within a rendered PDF page's text so the viewer can
 * highlight it. PDF.js exposes a page as a sequence of text items (short runs -
 * words, lines, fragments); a citation snippet usually spans several of them and
 * differs in whitespace. We match the snippet against the joined page text with
 * whitespace treated flexibly, then map the matched character range back to a
 * per-item highlight range the text layer can wrap in a <mark>.
 *
 * When the whole snippet is not found (OCR drift, trimmed quote), we fall back to
 * progressively shorter leading windows so the viewer still points at the
 * closest region rather than nothing.
 */

/** A highlight range within a single text item's string. */
export interface ItemRange {
  /** Index of the text item on the page. */
  item: number;
  /** Inclusive start / exclusive end within `items[item]`. */
  start: number;
  end: number;
}

/** The passage to highlight: one range per overlapping item. */
export interface PassageHighlight {
  ranges: ItemRange[];
  /** First highlighted item index, for scroll targeting. */
  firstItem: number;
}

const WHITESPACE = /\s+/g;

function normalize(text: string): string {
  return text.replace(WHITESPACE, ' ').trim();
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** Char offsets of each item within the joined page string. */
interface ItemSpan {
  start: number;
  end: number;
}

/**
 * Find the cited passage in a page's text items. Returns null when no window of
 * the snippet (down to three words) can be located on the page.
 */
export function locatePassage(
  items: readonly string[],
  snippet: string,
): PassageHighlight | null {
  const clean = normalize(snippet);
  if (!clean || items.length === 0) {
    return null;
  }

  // Join items with single spaces; remember where each lands so a matched char
  // range maps back to items. The joining space belongs to no item.
  let page = '';
  const spans: ItemSpan[] = [];
  for (const str of items) {
    const start = page.length;
    page += str;
    spans.push({start, end: page.length});
    page += ' ';
  }

  const words = clean.split(' ');
  const candidates = [clean];
  for (const size of [12, 8, 5, 3]) {
    if (words.length > size) {
      candidates.push(words.slice(0, size).join(' '));
    }
  }

  for (const candidate of candidates) {
    // Match with flexible whitespace so line breaks in the page text still hit.
    const pattern = escapeRegExp(candidate).replace(/ /g, '\\s+');
    const match = new RegExp(pattern, 'i').exec(page);
    if (match) {
      const found = toRanges(match.index, match.index + match[0].length, spans);
      if (found) {
        return found;
      }
    }
  }
  return null;
}

/** Intersect the matched page range with each item span. */
function toRanges(
  start: number,
  end: number,
  spans: readonly ItemSpan[],
): PassageHighlight | null {
  const ranges: ItemRange[] = [];
  for (let i = 0; i < spans.length; i++) {
    const overlapStart = Math.max(start, spans[i].start);
    const overlapEnd = Math.min(end, spans[i].end);
    if (overlapStart < overlapEnd) {
      ranges.push({
        item: i,
        start: overlapStart - spans[i].start,
        end: overlapEnd - spans[i].start,
      });
    }
  }
  if (ranges.length === 0) {
    return null;
  }
  return {ranges, firstItem: ranges[0].item};
}
