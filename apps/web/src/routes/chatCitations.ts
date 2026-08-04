/**
 * Answer citation markers. The streamed answer is markdown carrying inline
 * `[[cite:NODE_ID]]` markers right after the claims they support. These helpers
 * split those markers out of the prose and expose them to the markdown renderer
 * as citation nodes, so the render can replace each with a clickable chip mapped
 * to its reference (and drop any marker whose node has no reference).
 *
 * The transform runs on parsed text nodes, never on rendered HTML, so it stays
 * robust to how the markdown around a marker is structured.
 */

/** URL scheme used to smuggle a citation's node id through the markdown AST. */
export const CITE_SCHEME = 'cite:';

// A marker is `[[cite:NODE_ID]]`; the id is any run that is not a bracket.
const MARKER = /\[\[cite:([^\][]+)\]\]/g;

/** One piece of an answer text run: literal prose, or a citation anchor. */
export type CiteSegment =
  | {type: 'text'; value: string}
  | {type: 'cite'; nodeId: string};

/**
 * Split a text run into prose and citation segments. Empty text between two
 * adjacent markers is not emitted, so `a[[cite:x]][[cite:y]]b` yields
 * text, cite, cite, text.
 */
export function splitCiteMarkers(text: string): CiteSegment[] {
  const segments: CiteSegment[] = [];
  let last = 0;
  MARKER.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = MARKER.exec(text)) !== null) {
    if (match.index > last) {
      segments.push({type: 'text', value: text.slice(last, match.index)});
    }
    segments.push({type: 'cite', nodeId: match[1].trim()});
    last = match.index + match[0].length;
  }
  if (last < text.length) {
    segments.push({type: 'text', value: text.slice(last)});
  }
  return segments;
}

/**
 * Drop a partial trailing marker mid-stream, e.g. `... grew [[cite:ab` while the
 * closing `]]` has not arrived, so the raw marker never flashes in the answer.
 */
export function stripPartialMarker(text: string): string {
  return text.replace(/\[\[cite:[^\][]*$/, '');
}

/** Minimal mdast node shape this transform walks and rewrites. */
interface MdNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
}

/**
 * Default cap on chips kept per adjacent citation group: exactly one, the
 * single most relevant (first) source. The Sources strip still lists them all.
 */
const DEFAULT_MAX_CHIPS = 1;

/** Options controlling how adjacent citation chips are trimmed. */
export interface RemarkCitationsOptions {
  /**
   * Map a node id to a dedupe key so adjacent chips pointing at the same source
   * (same document + page range) collapse to one. Defaults to the node id, i.e.
   * only exact repeats of a node dedupe.
   */
  keyOf?: (nodeId: string) => string;
  /** Max chips kept per adjacent group; extras are dropped. */
  max?: number;
}

/**
 * Remark plugin: rewrite `[[cite:NODE_ID]]` markers inside text nodes into link
 * nodes carrying the node id under the `cite:` scheme. The markdown renderer
 * maps that `cite:` href back to a citation chip; a real link node is used
 * because it survives mdast->hast conversion without any custom handler.
 *
 * Adjacent chips are then deduped (same source page renders once) and capped to
 * `max`, so an over-citing model never produces a spammy chip cluster. Dropped
 * chips still live in the Sources strip, which is the complete list.
 */
export function remarkCitations(options: RemarkCitationsOptions = {}) {
  const keyOf = options.keyOf ?? ((nodeId: string) => nodeId);
  const max = options.max ?? DEFAULT_MAX_CHIPS;
  return (tree: unknown) => walk(tree as MdNode, keyOf, max);
}

function walk(
  node: MdNode,
  keyOf: (nodeId: string) => string,
  max: number,
): void {
  if (!node.children) {
    return;
  }
  const next: MdNode[] = [];
  for (const child of node.children) {
    if (
      child.type === 'text' &&
      typeof child.value === 'string' &&
      child.value.includes('[[cite:')
    ) {
      for (const segment of splitCiteMarkers(child.value)) {
        if (segment.type === 'text') {
          if (segment.value) {
            next.push({type: 'text', value: segment.value});
          }
        } else {
          next.push({
            type: 'link',
            url: `${CITE_SCHEME}${encodeURIComponent(segment.nodeId)}`,
            children: [],
          });
        }
      }
    } else {
      walk(child, keyOf, max);
      next.push(child);
    }
  }
  node.children = collapseCiteRuns(next, keyOf, max);
}

/** True for a link node carrying a `cite:` marker. */
function isCiteLink(node: MdNode): boolean {
  return (
    node.type === 'link' &&
    typeof node.url === 'string' &&
    node.url.startsWith(CITE_SCHEME)
  );
}

/** Dedupe key for a cite link: resolve its node id, then apply `keyOf`. */
function citeKey(node: MdNode, keyOf: (nodeId: string) => string): string {
  const nodeId = decodeURIComponent(node.url!.slice(CITE_SCHEME.length));
  return keyOf(nodeId);
}

/**
 * Collapse each run of directly-adjacent cite links: keep the first chip per
 * distinct source (by `keyOf`) up to `max`, dropping repeats and overflow. Runs
 * are the visible chip clusters `splitCiteMarkers` produces from stacked
 * markers; prose between claims breaks a run, so separate claims keep their own
 * chips.
 */
function collapseCiteRuns(
  children: MdNode[],
  keyOf: (nodeId: string) => string,
  max: number,
): MdNode[] {
  const out: MdNode[] = [];
  let i = 0;
  while (i < children.length) {
    if (!isCiteLink(children[i])) {
      out.push(children[i]);
      i++;
      continue;
    }
    let j = i;
    while (j < children.length && isCiteLink(children[j])) {
      j++;
    }
    const seen = new Set<string>();
    for (let k = i; k < j && seen.size < max; k++) {
      const key = citeKey(children[k], keyOf);
      if (seen.has(key)) {
        continue;
      }
      seen.add(key);
      out.push(children[k]);
    }
    i = j;
  }
  return out;
}
