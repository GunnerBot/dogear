/** Document library endpoints of the v1 API. */
import {ApiError, apiUrl, identityHeaders, request} from './client';
import type {Document, DocumentStatus, DocumentTreeNode} from './types';

/** Raw `DocumentOut` shape on the wire (snake_case). */
interface DocumentWire {
  id: string;
  filename: string;
  status: DocumentStatus;
  page_count: number | null;
  created_at: string;
}

/** Map a wire document onto the UI's camelCase domain type. */
function toDocument(wire: DocumentWire): Document {
  return {
    id: wire.id,
    filename: wire.filename,
    status: wire.status,
    pageCount: wire.page_count,
    createdAt: wire.created_at,
  };
}

/** List the tenant's documents, newest first (server-ordered). */
export async function listDocuments(signal?: AbortSignal): Promise<Document[]> {
  const wire = await request<DocumentWire[]>('/documents', {signal});
  return wire.map(toDocument);
}

/** Fetch a single document's metadata. */
export async function getDocument(
  id: string,
  signal?: AbortSignal,
): Promise<Document> {
  return toDocument(await request<DocumentWire>(`/documents/${id}`, {signal}));
}

/** Raw structural node on the wire (snake_case, PageIndex-style hierarchy). */
interface DocumentTreeNodeWire {
  node_id: string;
  title: string;
  summary?: string | null;
  /** 1-based page indices this section spans. */
  start_index: number;
  end_index: number;
  /** Nested subsections; absent/null on a leaf. */
  nodes?: DocumentTreeNodeWire[] | null;
}

/**
 * Map a wire tree node and its whole subtree onto the UI's domain shape. Page
 * indices map straight to 1-based pages, matching how references carry
 * `page_start`/`page_end` (see `wire.ts#mapReference`). `end_index` is clamped
 * to be at least `start_index` so a malformed range never renders backwards.
 *
 * ponytail: assumes `start_index`/`end_index` are already 1-based page numbers;
 * if the engine switches to 0-based, add the +1 here - one place covers every
 * caller and the viewer's page jump.
 */
export function mapTreeNode(wire: DocumentTreeNodeWire): DocumentTreeNode {
  return {
    id: wire.node_id,
    title: wire.title,
    summary: wire.summary ?? undefined,
    startPage: wire.start_index,
    endPage: Math.max(wire.end_index, wire.start_index),
    children: (wire.nodes ?? []).map(mapTreeNode),
  };
}

/**
 * `GET /documents/{id}/tree` response: the nodes live under `tree.nodes`. An
 * empty/absent tree means the doc is still indexing.
 */
interface DocumentTreeWire {
  document_id?: string;
  tree?: {nodes?: DocumentTreeNodeWire[] | null} | null;
}

/**
 * Pull the top-level node array out of a tree response. Real shape is the
 * `{tree: {nodes}}` object; a bare array is tolerated defensively in case the
 * engine ever reverts. A missing/empty tree (still indexing) yields `[]`.
 */
export function toTreeNodes(
  response: DocumentTreeWire | DocumentTreeNodeWire[] | null | undefined,
): DocumentTreeNode[] {
  const nodes = Array.isArray(response) ? response : response?.tree?.nodes;
  return (nodes ?? []).map(mapTreeNode);
}

/** Fetch a document's structural (section) tree, newest contract first. */
export async function getDocumentTree(
  id: string,
  signal?: AbortSignal,
): Promise<DocumentTreeNode[]> {
  const response = await request<DocumentTreeWire | DocumentTreeNodeWire[]>(
    `/documents/${id}/tree`,
    {signal},
  );
  return toTreeNodes(response);
}

/** Live byte-upload progress for a single file. */
export interface UploadProgress {
  /** Bytes sent so far. */
  loaded: number;
  /** Total bytes, or 0 when the browser can't measure it. */
  total: number;
  /** 0-100 integer; 0 while the total is unknown. */
  percent: number;
}

/** Map an XHR upload `progress` event onto a clamped 0-100 percentage. */
export function toUploadProgress(event: ProgressEvent): UploadProgress {
  const total = event.lengthComputable ? event.total : 0;
  const percent =
    total > 0 ? Math.min(100, Math.round((event.loaded / total) * 100)) : 0;
  return {loaded: event.loaded, total, percent};
}

interface UploadOptions {
  /** Called as bytes stream to the server, so the UI can show a live %. */
  onProgress?: (progress: UploadProgress) => void;
  signal?: AbortSignal;
}

/**
 * Upload a new PDF, reporting live byte progress. Uses XMLHttpRequest rather
 * than `fetch` because only XHR exposes upload progress events; it must add the
 * tenant identity headers itself (fetch's shared `request` does it otherwise).
 * Returns the created document in its initial (indexing) state.
 */
export function uploadDocument(
  file: File,
  {onProgress, signal}: UploadOptions = {},
): Promise<Document> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Upload aborted', 'AbortError'));
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open('POST', apiUrl('/documents'));
    xhr.setRequestHeader('Accept', 'application/json');
    for (const [name, value] of Object.entries(identityHeaders())) {
      xhr.setRequestHeader(name, value);
    }
    if (onProgress) {
      xhr.upload.onprogress = (event) => onProgress(toUploadProgress(event));
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(toDocument(JSON.parse(xhr.responseText) as DocumentWire));
        } catch {
          reject(new ApiError(xhr.status, 'Malformed response from server.'));
        }
      } else {
        reject(xhrError(xhr));
      }
    };
    xhr.onerror = () =>
      reject(new ApiError(0, 'Network error during upload.'));
    xhr.onabort = () =>
      reject(new DOMException('Upload aborted', 'AbortError'));
    signal?.addEventListener('abort', () => xhr.abort());

    const formData = new FormData();
    formData.append('file', file);
    xhr.send(formData);
  });
}

/** Read a failed upload XHR into an ApiError, mirroring `client.ts` (`{detail}`). */
function xhrError(xhr: XMLHttpRequest): ApiError {
  let message = `${xhr.status} ${xhr.statusText}`.trim();
  try {
    const body = JSON.parse(xhr.responseText) as unknown;
    if (body && typeof body === 'object') {
      if ('detail' in body && typeof body.detail === 'string') {
        message = body.detail;
      } else if ('message' in body && typeof body.message === 'string') {
        message = body.message;
      }
    }
    return new ApiError(xhr.status, message, body);
  } catch {
    return new ApiError(xhr.status, message);
  }
}

/**
 * Soft-delete a document: hides it from the library and new chats, but keeps
 * its tree so old citations still resolve. Backend returns 204 (no body).
 */
export async function deleteDocument(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  await request<void>(`/documents/${id}`, {method: 'DELETE', signal});
}

/**
 * URL to the raw document file (e.g. the PDF), suitable for passing to the
 * viewer. This is a plain URL rather than a fetch so PDF.js can range-request
 * it directly.
 */
export function documentFileUrl(id: string): string {
  return apiUrl(`/documents/${id}/file`);
}
