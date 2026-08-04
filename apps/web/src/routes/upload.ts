/**
 * Pure helpers for the upload panel's per-file state machine. Kept framework-free
 * so the transitions (uploading -> done / error, and "all settled?") are unit-testable.
 *
 * The Library drives the byte-upload phase here; once a file settles as `done`
 * the server takes over with background indexing, which the document rows show.
 */

/** One file's progress through the byte-upload phase. */
export interface UploadItem {
  id: string;
  name: string;
  /** 0-100, live while uploading. */
  percent: number;
  status: 'uploading' | 'done' | 'error';
  /** Human-readable failure reason when `status` is `error`. */
  error?: string;
}

const PDF_TYPE = 'application/pdf';
const DOCX_TYPE =
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document';

/**
 * The exact set dogear-api ingests, for the file input's `accept` and the
 * drag-drop filter: PDF (text or scanned - the engine OCRs scans) and Word
 * `.docx` (the engine converts to PDF). Extensions and content-types both,
 * so the picker matches whichever the OS reports.
 */
export const UPLOAD_ACCEPT = `${PDF_TYPE},.pdf,${DOCX_TYPE},.docx`;

/**
 * True when a file is a format the API accepts, matched the way the server
 * does: by extension or content-type. Magic-byte validation stays server-side;
 * this is the friendly up-front filter, not a security boundary.
 */
export function isSupportedUpload(file: {name: string; type: string}): boolean {
  const name = file.name.toLowerCase();
  return (
    name.endsWith('.pdf') ||
    name.endsWith('.docx') ||
    file.type === PDF_TYPE ||
    file.type === DOCX_TYPE
  );
}

/** Split a drop/pick into files we'll upload and ones to reject before upload. */
export function partitionUploads(files: readonly File[]): {
  accepted: File[];
  rejected: File[];
} {
  const accepted: File[] = [];
  const rejected: File[] = [];
  for (const file of files) {
    (isSupportedUpload(file) ? accepted : rejected).push(file);
  }
  return {accepted, rejected};
}

/** Apply a patch to one item by id, leaving the others untouched. */
export function updateUpload(
  items: readonly UploadItem[],
  id: string,
  patch: Partial<UploadItem>,
): UploadItem[] {
  return items.map((item) => (item.id === id ? {...item, ...patch} : item));
}

/** True once no file is still uploading (every item is done or errored). */
export function uploadsSettled(items: readonly UploadItem[]): boolean {
  return items.length > 0 && items.every((item) => item.status !== 'uploading');
}

/** True once every file uploaded cleanly - the cue to auto-dismiss the panel. */
export function uploadsAllSucceeded(items: readonly UploadItem[]): boolean {
  return items.length > 0 && items.every((item) => item.status === 'done');
}
