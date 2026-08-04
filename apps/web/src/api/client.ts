/**
 * Low-level HTTP client for the dogear v1 API.
 *
 * Wraps fetch with base-URL resolution, JSON handling, and typed errors. All
 * feature modules (documents, chat, sessions) build on this.
 */

/** Base URL of the API, from the build-time env. No trailing slash. */
const BASE_URL: string = (
  import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'
).replace(/\/$/, '');

/** API path prefix. The v1 API mounts its routers at the root, no version segment. */
const API_PREFIX = '';

/**
 * Tenant identity, sent on every request. Phase 0 has no auth: the API reads
 * the business/user from `X-Business-Id` / `X-User-Id` headers, so we source
 * them from build-time env with dev-tenant defaults.
 *
 * ponytail: env-configured single tenant; swap for real auth token/claims when
 * the IdP lands.
 */
const BUSINESS_ID: string =
  import.meta.env.VITE_BUSINESS_ID ?? '00000000-0000-0000-0000-000000000001';
const USER_ID: string =
  import.meta.env.VITE_USER_ID ?? '00000000-0000-0000-0000-000000000002';

/**
 * Tenant identity headers sent on every request. Exposed so streaming callers
 * that manage their own fetch (the chat SSE stream) send the same identity.
 */
export function identityHeaders(): Record<string, string> {
  return {'X-Business-Id': BUSINESS_ID, 'X-User-Id': USER_ID};
}

/** An error raised when the API responds with a non-2xx status. */
export class ApiError extends Error {
  readonly status: number;
  readonly body?: unknown;

  constructor(status: number, message: string, body?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.body = body;
  }
}

/** Build a fully-qualified URL for an API path with optional query params. */
export function apiUrl(
  path: string,
  query?: Record<string, string | number | undefined>,
): string {
  const url = new URL(`${BASE_URL}${API_PREFIX}${path}`);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined) {
        url.searchParams.set(key, String(value));
      }
    }
  }
  return url.toString();
}

interface RequestOptions {
  method?: string;
  query?: Record<string, string | number | undefined>;
  /** JSON body; mutually exclusive with `formData`. */
  body?: unknown;
  formData?: FormData;
  signal?: AbortSignal;
}

/** Perform a request and parse a JSON response, throwing ApiError on failure. */
export async function request<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const {method = 'GET', query, body, formData, signal} = options;

  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...identityHeaders(),
  };
  let payload: BodyInit | undefined;
  if (formData) {
    payload = formData;
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }

  const response = await fetch(apiUrl(path, query), {
    method,
    headers,
    body: payload,
    signal,
  });

  if (!response.ok) {
    throw await toApiError(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

/** Read a failed response into an ApiError, tolerating non-JSON bodies. */
async function toApiError(response: Response): Promise<ApiError> {
  let body: unknown;
  let message = `${response.status} ${response.statusText}`;
  try {
    body = await response.json();
    // FastAPI reports errors as `{detail: string}`; tolerate a `message` too.
    if (body && typeof body === 'object') {
      if ('detail' in body && typeof body.detail === 'string') {
        message = body.detail;
      } else if ('message' in body && typeof body.message === 'string') {
        message = body.message;
      }
    }
  } catch {
    // Body was not JSON; keep the status-line message.
  }
  return new ApiError(response.status, message, body);
}
