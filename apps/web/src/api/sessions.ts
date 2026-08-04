/**
 * Chat session endpoints of the v1 API.
 *
 * Reconciled to the same contract documents wire against (verified pattern):
 * list endpoints return a bare array (not a `Page<T>` envelope) and payloads
 * are snake_case, mapped here onto the camelCase domain types.
 */
import {request} from './client';
import type {ChatMessage, Session} from './types';
import {mapReference, type ReferenceWire} from './wire';

/** Raw `Session` shape on the wire. */
interface SessionWire {
  id: string;
  title: string;
  document_ids: string[];
  created_at: string;
  updated_at: string;
}

/** Raw `ChatMessage` shape on the wire. */
interface ChatMessageWire {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  references?: ReferenceWire[] | null;
  created_at: string;
}

/** Map a wire session onto the UI's domain type. */
export function mapSession(wire: SessionWire): Session {
  return {
    id: wire.id,
    title: wire.title,
    documentIds: wire.document_ids ?? [],
    createdAt: wire.created_at,
    updatedAt: wire.updated_at,
  };
}

/** Map a wire message onto the UI's domain type. */
export function mapMessage(wire: ChatMessageWire): ChatMessage {
  return {
    id: wire.id,
    role: wire.role,
    content: wire.content,
    references: (wire.references ?? []).map(mapReference),
    createdAt: wire.created_at,
  };
}

/** List the user's chat sessions, newest first (server-ordered). */
export async function listSessions(signal?: AbortSignal): Promise<Session[]> {
  const wire = await request<SessionWire[]>('/sessions', {signal});
  return wire.map(mapSession);
}

/** Fetch a single session. */
export async function getSession(
  id: string,
  signal?: AbortSignal,
): Promise<Session> {
  return mapSession(await request<SessionWire>(`/sessions/${id}`, {signal}));
}

/** Create a new session scoped to a set of documents. */
export async function createSession(
  documentIds: string[],
  title?: string,
  signal?: AbortSignal,
): Promise<Session> {
  return mapSession(
    await request<SessionWire>('/sessions', {
      method: 'POST',
      body: {document_ids: documentIds, title},
      signal,
    }),
  );
}

/** Soft-delete a session: drops it from the sidebar. Backend returns 204. */
export async function deleteSession(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  await request<void>(`/sessions/${id}`, {method: 'DELETE', signal});
}

/** Fetch the message history for a session, oldest first. */
export async function getSessionMessages(
  id: string,
  signal?: AbortSignal,
): Promise<ChatMessage[]> {
  const wire = await request<ChatMessageWire[]>(`/sessions/${id}/messages`, {
    signal,
  });
  return wire.map(mapMessage);
}
