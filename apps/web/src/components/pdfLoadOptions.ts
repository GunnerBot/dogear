/**
 * PDF.js load options for the source viewer.
 *
 * react-pdf forwards these straight to PDF.js's `getDocument`, whose own fetch
 * does not go through the API client. The file endpoint requires tenant
 * identity headers, so attach them here or PDF.js's request 401s. Kept in its
 * own module (a stable, module-level reference) so `PdfViewer` can pass it
 * without triggering re-loads, and so the component file stays a
 * component-only export (react-refresh).
 */
import {identityHeaders} from '../api/client';

export const pdfLoadOptions = {httpHeaders: identityHeaders()};
