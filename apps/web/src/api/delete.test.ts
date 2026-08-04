import {afterEach, describe, expect, it, vi} from 'vitest';
import {deleteDocument} from './documents';
import {deleteSession} from './sessions';

/** Minimal 204 response the client accepts (no body to parse). */
function noContent() {
  return {ok: true, status: 204} as Response;
}

function stubFetch() {
  const fetchMock = vi.fn().mockResolvedValue(noContent());
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('delete endpoints issue DELETE with tenant identity headers', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('deleteDocument -> DELETE /documents/:id', async () => {
    const fetchMock = stubFetch();
    await deleteDocument('doc-1');

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(String(url)).toMatch(/\/documents\/doc-1$/);
    expect(init.method).toBe('DELETE');
    const headers = init.headers as Record<string, string>;
    expect(headers['X-Business-Id']).toBeTruthy();
    expect(headers['X-User-Id']).toBeTruthy();
  });

  it('deleteSession -> DELETE /sessions/:id', async () => {
    const fetchMock = stubFetch();
    await deleteSession('s-9');

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(String(url)).toMatch(/\/sessions\/s-9$/);
    expect(init.method).toBe('DELETE');
    const headers = init.headers as Record<string, string>;
    expect(headers['X-Business-Id']).toBeTruthy();
    expect(headers['X-User-Id']).toBeTruthy();
  });
});
