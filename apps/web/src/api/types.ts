/**
 * Typed shapes for the dogear v1 API contract.
 *
 * These are hand-derived from the documented endpoint surface so the UI can be
 * built against a stable interface now. The api repo owns the authoritative
 * OpenAPI spec; when it is available these should be regenerated / reconciled
 * against it. Treat anything here as best-effort until then.
 */

/**
 * Processing lifecycle of an uploaded document. Mirrors the API's
 * `DocumentStatus` enum: a fresh upload is `indexing` until the ingestion job
 * flips it to `ready` or `failed`.
 */
export type DocumentStatus =
  | 'uploading'
  | 'indexing'
  | 'ready'
  | 'failed';

/**
 * A document in the user's library, as consumed by the UI. Reconciled against
 * the real `DocumentOut` contract; `documents.ts` maps the wire shape onto this.
 */
export interface Document {
  id: string;
  /** Original filename as uploaded; doubles as the display name. */
  filename: string;
  status: DocumentStatus;
  /** Null until ingestion determines the page count. */
  pageCount: number | null;
  /** ISO-8601 upload timestamp. */
  createdAt: string;
}

/** A paginated list envelope returned by list endpoints. */
export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

/**
 * A node in a document's structural tree (PageIndex-style hierarchy of
 * sections). Children are nested; leaf nodes carry a page range.
 */
export interface DocumentTreeNode {
  id: string;
  title: string;
  /** One-line section summary, when the engine provides one. */
  summary?: string;
  /** 1-based inclusive page range this node spans. */
  startPage: number;
  endPage: number;
  children: DocumentTreeNode[];
}

/** A reference (citation) attached to a chat answer. */
export interface Reference {
  /**
   * Stable identity of this citation, `documentId#nodeId`. Node ids repeat
   * across documents, so the document scopes them.
   */
  id: string;
  /**
   * Citation anchor: the node id carried by the `[[cite:NODE_ID]]` markers in
   * the answer markdown. Equals `id`; named separately so the marker->chip
   * transform reads by intent. Every marker's node appears in the answer's
   * references, so an unmatched marker is dropped.
   */
  nodeId: string;
  documentId: string;
  /**
   * Display name of the source document. The streaming contract omits it (the
   * reference carries only ids + pages), so the view resolves it from the
   * loaded library by `documentId` and falls back to this when present.
   */
  documentName?: string;
  /** 1-based first page of the cited range; the viewer jumps here. */
  page: number;
  /**
   * 1-based last page of the cited range. Equal to `page` for a single-page
   * citation; omitted when the API reports only a single page.
   */
  endPage?: number;
  /** Human label shown on the chip, e.g. "p.12" or "p.12-14". */
  label: string;
  /** Snippet of the cited text, when available. */
  snippet?: string;
  /**
   * How the source was proven relevant, when the API says so. `lexical` means a
   * literal from the question was found verbatim in this page's text and
   * `filename` means it was found in the document's name - both are proof, not
   * the structural router's guess. Omitted for a structural (router) selection,
   * and omitted entirely by an API that predates the hybrid-retrieval contract.
   */
  match?: 'lexical' | 'filename';
}

/**
 * One step of the assistant's running reasoning trace, streamed as it works.
 * The `type` is open-ended (e.g. `read_structure`, `read_pages`, `thought`): the
 * UI maps known kinds to icons and falls back for anything else. `detail`, when
 * present, is the source document the step concerns and drives grouping.
 */
export interface TraceStep {
  type: string;
  /** Human-readable line, e.g. "Read pages 5, 12, 13 from 'report.pdf'". */
  label: string;
  /** Grouping context, typically the source document filename. */
  detail?: string;
}

/** A single message in a chat session. */
export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  references: Reference[];
  /** Reasoning-trace steps captured while the answer streamed, if any. */
  trace?: TraceStep[];
  /** Suggested follow-up questions returned with the answer, if any. */
  followUps?: string[];
  createdAt: string;
}

/** A chat session scoped to a set of documents. */
export interface Session {
  id: string;
  title: string;
  documentIds: string[];
  createdAt: string;
  updatedAt: string;
}

/** Request body to open a chat stream. */
export interface ChatRequest {
  sessionId?: string;
  documentIds: string[];
  question: string;
}

/**
 * A single event emitted over the chat SSE stream. The server sends a sequence
 * of these; a `done` event terminates the stream.
 */
export type ChatStreamEvent =
  | {type: 'token'; text: string}
  | {type: 'reference'; reference: Reference}
  | {type: 'trace'; step: TraceStep}
  | {
      type: 'done';
      messageId: string;
      references: Reference[];
      followUps?: string[];
    }
  | {type: 'error'; message: string};

/** Body for creating a document via upload. */
export interface UploadRequest {
  file: File;
  name?: string;
}
