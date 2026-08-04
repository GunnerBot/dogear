/**
 * Shared wire (snake_case) shapes and mappers to the camelCase domain types.
 *
 * The API speaks snake_case and both the sessions endpoints and the chat SSE
 * stream carry references, so the reference mapper lives here rather than being
 * duplicated in each module.
 */
import type {Reference} from './types';

/**
 * Raw `Reference` shape on the wire. The current contract keys a reference by
 * `node_id` (matching the `[[cite:NODE_ID]]` answer markers) and carries the
 * cited page as `page_start`/`page_end`. Legacy field names (`id`, `page`,
 * `end_page`, `document_name`) are tolerated so a lagging history endpoint keeps
 * mapping cleanly.
 */
export interface ReferenceWire {
  node_id?: string;
  id?: string;
  document_id: string;
  document_name?: string | null;
  page_start?: number;
  page_end?: number | null;
  page?: number;
  end_page?: number | null;
  label?: string | null;
  snippet?: string | null;
  /**
   * Proof of relevance, per the hybrid-retrieval contract. Optional: an API that
   * has not shipped lexical search omits it and the UI stays quiet.
   */
  match?: 'lexical' | 'filename' | null;
}

/** Human label for a (possibly multi-page) citation, e.g. "p.12" or "p.12-14". */
export function pageLabel(page: number, endPage?: number): string {
  return endPage && endPage > page ? `p.${page}-${endPage}` : `p.${page}`;
}

/** Map a wire reference onto the UI's domain `Reference`. */
export function mapReference(wire: ReferenceWire): Reference {
  const nodeId = wire.node_id ?? wire.id ?? '';
  const page = wire.page_start ?? wire.page ?? 1;
  const rawEnd = wire.page_end ?? wire.end_page ?? undefined;
  const endPage = rawEnd != null && rawEnd > page ? rawEnd : undefined;
  return {
    // Node ids are only unique within a document (the engine numbers each tree
    // from "0000"), so scope the identity by document or two sources from
    // different documents collide - same React key, same "active" row.
    id: `${wire.document_id}#${nodeId}`,
    nodeId,
    documentId: wire.document_id,
    documentName: wire.document_name ?? undefined,
    page,
    endPage,
    label: wire.label || pageLabel(page, endPage),
    snippet: wire.snippet ?? undefined,
    match: wire.match ?? undefined,
  };
}
