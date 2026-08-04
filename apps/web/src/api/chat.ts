/**
 * Chat streaming endpoint of the v1 API.
 *
 * The server answers a question over Server-Sent Events: a sequence of JSON
 * events (tokens, references, a terminal done). EventSource only supports GET,
 * so we POST and parse the SSE frames off the fetch body stream ourselves.
 */
import {ApiError, apiUrl, identityHeaders} from './client';
import type {ChatRequest, ChatStreamEvent, TraceStep} from './types';
import {mapReference, type ReferenceWire} from './wire';

/**
 * Open a chat stream and yield events as they arrive. Cancel via `signal`.
 *
 * @example
 * for await (const event of streamChat(req, {signal})) {
 *   if (event.type === 'token') append(event.text);
 * }
 */
export async function* streamChat(
  body: ChatRequest,
  options: {signal?: AbortSignal} = {},
): AsyncGenerator<ChatStreamEvent> {
  const response = await fetch(apiUrl('/chat'), {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...identityHeaders(),
    },
    body: JSON.stringify(toWireRequest(body)),
    signal: options.signal,
  });

  if (!response.ok || !response.body) {
    throw new ApiError(
      response.status,
      `chat stream failed: ${response.status} ${response.statusText}`,
    );
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) {
        break;
      }
      buffer += value;

      // SSE frames are separated by a blank line.
      let boundary = buffer.indexOf('\n\n');
      while (boundary !== -1) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const event = parseFrame(frame);
        if (event) {
          yield event;
        }
        boundary = buffer.indexOf('\n\n');
      }
    }
  } finally {
    reader.releaseLock();
  }
}

/**
 * Map the camelCase request onto the snake_case wire body the API expects. The
 * question is sent as `content` (the message body field the endpoint requires).
 */
function toWireRequest(body: ChatRequest): Record<string, unknown> {
  return {
    session_id: body.sessionId,
    document_ids: body.documentIds,
    content: body.question,
  };
}

/**
 * Raw event shape before reference normalization. The stream opens with a
 * `session` frame carrying the assigned session id; our flow creates the session
 * up front, so it is parsed and ignored rather than treated as unknown.
 */
type RawEvent =
  | {type: 'token'; text: string}
  | {type: 'reference'; reference: ReferenceWire}
  | {type: 'trace'; step?: TraceStep}
  | {type: 'session'; session_id?: string}
  | {
      type: 'done';
      messageId?: string;
      message_id?: string;
      references?: ReferenceWire[] | null;
      follow_ups?: string[] | null;
      followUps?: string[] | null;
    }
  | {type: 'error'; message: string};

/**
 * Parse one SSE frame into a typed, normalized event, or null if it carries no
 * data. Reference and done payloads arrive snake_case and are mapped here so the
 * rest of the app only ever sees the camelCase domain shapes.
 */
export function parseFrame(frame: string): ChatStreamEvent | null {
  const data = frame
    .split('\n')
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice(5).trim())
    .join('\n');

  if (!data || data === '[DONE]') {
    return null;
  }
  let raw: RawEvent;
  try {
    raw = JSON.parse(data) as RawEvent;
  } catch {
    return {type: 'error', message: 'malformed stream event'};
  }
  switch (raw.type) {
    case 'reference':
      return {type: 'reference', reference: mapReference(raw.reference)};
    case 'trace':
      // A step with no label carries nothing to render; drop it.
      return raw.step?.label ? {type: 'trace', step: raw.step} : null;
    case 'done':
      return {
        type: 'done',
        messageId: raw.messageId ?? raw.message_id ?? '',
        references: (raw.references ?? []).map(mapReference),
        followUps: raw.follow_ups ?? raw.followUps ?? [],
      };
    case 'session':
      return null; // Session id is established by our create-session call.
    case 'token':
    case 'error':
      return raw;
    default:
      return {type: 'error', message: 'unknown stream event'};
  }
}
