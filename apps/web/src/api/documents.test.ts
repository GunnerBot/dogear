import {afterEach, describe, expect, it, vi} from 'vitest';
import {ApiError} from './client';
import {toUploadProgress, uploadDocument} from './documents';

describe('toUploadProgress (byte-upload percentage)', () => {
  const ev = (p: Partial<ProgressEvent>) => p as ProgressEvent;

  it('maps a computable event to a rounded 0-100 percent', () => {
    expect(toUploadProgress(ev({lengthComputable: true, loaded: 50, total: 100}))).toEqual({
      loaded: 50,
      total: 100,
      percent: 50,
    });
    expect(
      toUploadProgress(ev({lengthComputable: true, loaded: 1, total: 3})).percent,
    ).toBe(33);
  });

  it('reports 0% while the total is unknown (not computable)', () => {
    expect(toUploadProgress(ev({lengthComputable: false, loaded: 40, total: 0}))).toEqual({
      loaded: 40,
      total: 0,
      percent: 0,
    });
  });

  it('clamps to 100 if the server counts past the reported total', () => {
    expect(
      toUploadProgress(ev({lengthComputable: true, loaded: 120, total: 100})).percent,
    ).toBe(100);
  });
});

/** Minimal XMLHttpRequest stand-in the upload path can drive in a node test. */
class MockXhr {
  static last: MockXhr | undefined;
  upload: {onprogress: ((e: ProgressEvent) => void) | null} = {onprogress: null};
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  method = '';
  url = '';
  headers: Record<string, string> = {};
  status = 0;
  statusText = '';
  responseText = '';

  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  send() {
    MockXhr.last = this;
  }
  abort() {
    this.onabort?.();
  }
}

describe('uploadDocument (XHR upload with progress)', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('sends tenant headers, streams progress, and resolves the created document', async () => {
    vi.stubGlobal('XMLHttpRequest', MockXhr);
    const seen: number[] = [];
    const pending = uploadDocument(new Blob(['pdf']) as unknown as File, {
      onProgress: (p) => seen.push(p.percent),
    });

    const xhr = MockXhr.last!;
    expect(xhr.method).toBe('POST');
    expect(xhr.url).toMatch(/\/documents$/);
    expect(xhr.headers['X-Business-Id']).toBeTruthy();
    expect(xhr.headers['X-User-Id']).toBeTruthy();

    xhr.upload.onprogress!({lengthComputable: true, loaded: 50, total: 100} as ProgressEvent);
    xhr.upload.onprogress!({lengthComputable: true, loaded: 100, total: 100} as ProgressEvent);
    xhr.status = 201;
    xhr.responseText = JSON.stringify({
      id: 'd1',
      filename: 'a.pdf',
      status: 'indexing',
      page_count: null,
      created_at: '2026-07-23',
    });
    xhr.onload!();

    await expect(pending).resolves.toEqual({
      id: 'd1',
      filename: 'a.pdf',
      status: 'indexing',
      pageCount: null,
      createdAt: '2026-07-23',
    });
    expect(seen).toEqual([50, 100]);
  });

  it('rejects with the FastAPI detail on a non-2xx response', async () => {
    vi.stubGlobal('XMLHttpRequest', MockXhr);
    const pending = uploadDocument(new Blob(['pdf']) as unknown as File);
    const xhr = MockXhr.last!;
    xhr.status = 422;
    xhr.responseText = JSON.stringify({detail: 'Only PDF files are accepted.'});
    xhr.onload!();

    await expect(pending).rejects.toMatchObject({
      name: 'ApiError',
      status: 422,
      message: 'Only PDF files are accepted.',
    });
    await expect(pending).rejects.toBeInstanceOf(ApiError);
  });
});
