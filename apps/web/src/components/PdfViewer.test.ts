import {describe, expect, it} from 'vitest';
import {identityHeaders} from '../api/client';
import {pdfLoadOptions} from './pdfLoadOptions';

describe('pdfLoadOptions', () => {
  it('carries the tenant identity headers so PDF.js does not 401', () => {
    // PDF.js fetches the file itself, outside the API client, so the loader
    // options must attach the same identity headers every API request sends.
    expect(pdfLoadOptions.httpHeaders).toEqual(identityHeaders());
    expect(pdfLoadOptions.httpHeaders).toHaveProperty('X-Business-Id');
    expect(pdfLoadOptions.httpHeaders).toHaveProperty('X-User-Id');
  });
});
