/**
 * Framework-free helpers for the Chat view, kept pure so the stream-folding and
 * citation logic is unit-testable without React or the network.
 */
import {
  documentFileUrl,
  type ChatStreamEvent,
  type Reference,
  type TraceStep,
} from '../api';

/** Accumulated state of a single streaming assistant answer. */
export interface StreamingAnswer {
  /** Answer text so far, appended token by token. */
  content: string;
  /** Citations gathered from `reference` events, de-duplicated by id. */
  references: Reference[];
  /** Reasoning-trace steps, in arrival order, from `trace` events. */
  trace: TraceStep[];
  /** Suggested follow-up questions, delivered on the terminal `done` event. */
  followUps: string[];
  /** Server message id, set by the terminal `done` event. */
  messageId: string | null;
  /** Terminal error message, if the stream failed. */
  error: string | null;
  /** True once a `done` or `error` event has arrived. */
  done: boolean;
}

/** The zero value a stream folds onto. */
export const EMPTY_ANSWER: StreamingAnswer = {
  content: '',
  references: [],
  trace: [],
  followUps: [],
  messageId: null,
  error: null,
  done: false,
};

/** Fold one stream event into the running answer. Pure - returns new state. */
export function reduceAnswer(
  state: StreamingAnswer,
  event: ChatStreamEvent,
): StreamingAnswer {
  switch (event.type) {
    case 'token':
      return {...state, content: state.content + event.text};
    case 'reference':
      if (state.references.some((r) => r.id === event.reference.id)) {
        return state;
      }
      return {...state, references: [...state.references, event.reference]};
    case 'trace':
      return {...state, trace: [...state.trace, event.step]};
    case 'done':
      return {
        ...state,
        messageId: event.messageId,
        references: mergeReferences(state.references, event.references),
        followUps: event.followUps ?? [],
        done: true,
      };
    case 'error':
      return {...state, error: event.message, done: true};
  }
}

/** Union two reference lists, de-duplicated by id, keeping first-seen order. */
function mergeReferences(
  existing: readonly Reference[],
  incoming: readonly Reference[],
): Reference[] {
  const seen = new Set(existing.map((r) => r.id));
  return [...existing, ...incoming.filter((r) => !seen.has(r.id))];
}

/** A run of consecutive trace steps that concern the same document. */
export interface TraceGroup {
  /** The document the run concerns, or null for steps with no `detail`. */
  document: string | null;
  steps: TraceStep[];
}

/**
 * Group trace steps into runs by their `detail` (the source document), so the
 * panel can render a document header once and indent its steps beneath it.
 * Grouping is by *consecutive* detail, preserving arrival order - a step that
 * returns to an earlier document opens a fresh group rather than merging back.
 */
export function groupTraceSteps(steps: readonly TraceStep[]): TraceGroup[] {
  const groups: TraceGroup[] = [];
  for (const step of steps) {
    const document = step.detail || null;
    const last = groups[groups.length - 1];
    if (last && last.document === document) {
      last.steps.push(step);
    } else {
      groups.push({document, steps: [step]});
    }
  }
  return groups;
}

/**
 * One-line summary of a finished trace, shown when the panel is collapsed
 * (PageIndex-style), e.g. "Read 2 documents · 5 steps".
 */
export function summarizeTrace(steps: readonly TraceStep[]): string {
  const stepLabel = `${steps.length} step${steps.length === 1 ? '' : 's'}`;
  const docs = new Set(steps.map((s) => s.detail).filter(Boolean));
  if (docs.size === 0) {
    return `Reasoning · ${stepLabel}`;
  }
  return `Read ${docs.size} document${docs.size === 1 ? '' : 's'} · ${stepLabel}`;
}

/**
 * Distinct cited locations, first occurrence wins. The engine can cite several
 * tree nodes that land on the same document and page range; they are the same
 * thing to a reader - identical rows opening the identical page - so the panel
 * lists each location once.
 */
export function distinctSources(refs: readonly Reference[]): Reference[] {
  const seen = new Set<string>();
  return refs.filter((ref) => {
    const key = `${ref.documentId}|${ref.page}|${ref.endPage ?? ''}`;
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
    return true;
  });
}

/** Counts behind the "Sources: N citations · M documents" strip. */
export function summarizeReferences(refs: readonly Reference[]): {
  references: number;
  documents: number;
} {
  return {
    references: refs.length,
    documents: new Set(refs.map((r) => r.documentId)).size,
  };
}

// Rare-literal candidates in a question: a quoted span, or a code-like token
// (contains a digit, or an internal hyphen/underscore/period). Mirrors the
// api-side literal extraction so the UI names the same strings the search did.
const QUOTED_RE = /"([^"]+)"|'([^']+)'/g;
const WORD_RE = /[^\s,;:()[\]]+/g;
const CODE_LIKE_RE = /\d|(?<=\w)[-_.](?=\w)/;

/**
 * Rare literal strings a question is searching for, longest first so the most
 * specific one is reported. Trailing punctuation is trimmed; anything shorter
 * than three characters is dropped as noise.
 */
export function queryLiterals(question: string): string[] {
  const literals = new Set<string>();
  for (const m of question.matchAll(QUOTED_RE)) {
    const quoted = (m[1] ?? m[2]).trim();
    if (quoted) literals.add(quoted);
  }
  for (const word of question.match(WORD_RE) ?? []) {
    const token = word.replace(/^\W+|\W+$/g, '');
    if (token.length >= 3 && CODE_LIKE_RE.test(token)) literals.add(token);
  }
  return [...literals].sort((a, b) => b.length - a.length);
}

/** A proven reason to trust a source, as shown under its row. */
export interface SourceEvidence {
  /** Where the literal was proven to appear. */
  where: 'page' | 'filename';
  /** The literal string that matched, when it is known. */
  literal?: string;
}

/**
 * Why a source is trustworthy, if it is provably so. The API states it on the
 * reference once hybrid retrieval ships (`match`); until then the one thing the
 * UI can prove by itself is a filename hit - it holds both the question and the
 * document name, so it can check the literal is really there. Everything else
 * returns null: a structural pick is a guess and must not be dressed as proof.
 */
export function sourceEvidence(
  ref: Reference,
  documentName: string,
  question: string,
): SourceEvidence | null {
  const literals = queryLiterals(question);
  const inName = literals.find((literal) =>
    documentName.toLowerCase().includes(literal.toLowerCase()),
  );
  if (ref.match === 'lexical') {
    // The API does not say *which* literal it hit, so only name one when the
    // question left no ambiguity.
    return {
      where: 'page',
      literal: literals.length === 1 ? literals[0] : undefined,
    };
  }
  if (ref.match === 'filename' || inName) {
    return {where: 'filename', literal: inName ?? literals[0]};
  }
  return null;
}

/** Plain-language evidence line for a source row. */
export function evidenceLabel(evidence: SourceEvidence): string {
  const where = evidence.where === 'page' ? 'on this page' : 'in the filename';
  return evidence.literal
    ? `Exact match for "${evidence.literal}" ${where}`
    : `Exact text match ${where}`;
}

/**
 * The question a given message answers: the nearest preceding user message.
 * Empty when there is none (a history that opens with an assistant turn).
 */
export function questionBefore(
  messages: readonly {role: string; content: string}[],
  index: number,
): string {
  for (let i = index - 1; i >= 0; i--) {
    if (messages[i].role === 'user') return messages[i].content;
  }
  return '';
}

/** A document opened in the split source viewer, derived from a reference. */
export interface ActiveSource {
  /** The reference that opened it, so the strip can mark the active chip. */
  referenceId: string;
  documentId: string;
  fileUrl: string;
  title: string;
  /** 1-based page to jump to. */
  page: number;
  /** 1-based last page of the cited range, when the citation spans pages. */
  endPage?: number;
  /** Cited text, used to locate and highlight the exact passage on the page. */
  snippet?: string;
}

/**
 * Wire a reference chip to the viewer: correct document file + cited page +
 * passage. `title` falls back to the passed name when the reference carries no
 * document name (the streaming contract omits it); the caller can override with
 * a name resolved from the loaded library.
 */
export function referenceToSource(ref: Reference, title?: string): ActiveSource {
  return {
    referenceId: ref.id,
    documentId: ref.documentId,
    fileUrl: documentFileUrl(ref.documentId),
    title: title || ref.documentName || 'Document',
    page: ref.page,
    endPage: ref.endPage,
    snippet: ref.snippet,
  };
}
