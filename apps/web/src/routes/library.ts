/** Pure helpers for the Library view - kept framework-free so they are unit-testable. */
import type {Document} from '../api';

/**
 * Whether any document is still being ingested. This is the poll gate: the
 * Library keeps refetching only while this is true, then stops.
 */
export function hasIndexing(docs: readonly Document[]): boolean {
  return docs.some((doc) => doc.status === 'indexing' || doc.status === 'uploading');
}

/** A document that just finished indexing, for the completion toast. */
export interface StatusTransition {
  id: string;
  filename: string;
  to: 'ready' | 'failed';
}

/**
 * Compare a previous poll snapshot against the latest list and report documents
 * that just left an in-progress state (indexing/uploading) for a terminal one
 * (ready/failed). This drives the completion toasts.
 *
 * Documents missing from `prev` never fire - so the first load, or a page
 * refresh over already-settled docs, stays quiet; only a status that changed
 * under the user's eyes is announced. A null `prev` (nothing polled yet) yields
 * nothing.
 */
export function detectCompletions(
  prev: readonly Document[] | null,
  next: readonly Document[],
): StatusTransition[] {
  if (!prev) {
    return [];
  }
  const before = new Map(prev.map((doc) => [doc.id, doc.status]));
  const out: StatusTransition[] = [];
  for (const doc of next) {
    const was = before.get(doc.id);
    const wasInProgress = was === 'indexing' || was === 'uploading';
    if (wasInProgress && (doc.status === 'ready' || doc.status === 'failed')) {
      out.push({id: doc.id, filename: doc.filename, to: doc.status});
    }
  }
  return out;
}

/**
 * Drop the given ids from the loaded list. Used to update the library
 * optimistically after a successful delete, without a refetch.
 */
export function removeDocuments(
  docs: readonly Document[],
  ids: ReadonlySet<string>,
): Document[] {
  return docs.filter((doc) => !ids.has(doc.id));
}

/**
 * Client-side search over the loaded list: case-insensitive substring match on
 * the filename. A blank/whitespace query returns the list unchanged.
 */
export function filterDocuments(
  docs: readonly Document[],
  query: string,
): Document[] {
  const needle = query.trim().toLowerCase();
  if (!needle) {
    return [...docs];
  }
  return docs.filter((doc) => doc.filename.toLowerCase().includes(needle));
}
