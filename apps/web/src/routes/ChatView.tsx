/**
 * Chat screen. The end-to-end product loop: pick a document scope, ask a
 * question, watch the answer stream in with citations, and click a citation to
 * open its source PDF in a split view beside the conversation.
 *
 * Sessions live in a left sidebar (per-user history); selecting one loads its
 * messages, "New chat" starts fresh. State is plain React - no store needed at
 * this size; the stream folding and citation logic are in the pure `./chat`
 * helpers, exercised by unit tests.
 */
import {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {
  ApiError,
  createSession,
  deleteSession,
  getSessionMessages,
  listDocuments,
  listSessions,
  type ChatMessage,
  type Document,
  type Reference,
  type Session,
  type TraceStep,
} from '../api';
import {ConfirmDialog} from '../components/ConfirmDialog';
import {Icon} from '../components/Icon';
import {PdfViewer} from '../components/PdfViewer';
import {useToast} from '../components/toast-context';
import {AnswerMarkdown} from './AnswerMarkdown';
import {DocumentPicker} from './DocumentPicker';
import {FollowUps, TracePanel} from './TracePanel';
import {SessionsSidebar} from './SessionsSidebar';
import {
  distinctSources,
  evidenceLabel,
  questionBefore,
  referenceToSource,
  sourceEvidence,
  summarizeReferences,
  type ActiveSource,
} from './chat';
import {useChat} from './useChat';
import styles from './ChatView.module.css';

export function ChatView() {
  const [documents, setDocuments] = useState<Document[] | null>(null);
  const [documentsError, setDocumentsError] = useState<string | null>(null);
  const [sessions, setSessions] = useState<Session[] | null>(null);
  const [sessionsError, setSessionsError] = useState<string | null>(null);

  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [messagesError, setMessagesError] = useState<string | null>(null);
  const [selectedDocIds, setSelectedDocIds] = useState<ReadonlySet<string>>(
    new Set(),
  );

  const [question, setQuestion] = useState('');
  const [composerError, setComposerError] = useState<string | null>(null);
  const [activeSource, setActiveSource] = useState<ActiveSource | null>(null);
  const [pendingDelete, setPendingDelete] = useState<Session | null>(null);
  const [deleting, setDeleting] = useState(false);
  const showToast = useToast();

  const {answer, streaming, send, reset} = useChat();
  const localId = useRef(0);
  const lastTurn = useRef<{documentIds: string[]; question: string} | null>(
    null,
  );
  const bodyRef = useRef<HTMLDivElement>(null);

  const loadDocuments = useCallback(async (signal?: AbortSignal) => {
    try {
      setDocuments(await listDocuments(signal));
      setDocumentsError(null);
    } catch (err) {
      if (signal?.aborted) return;
      setDocumentsError(errorMessage(err, 'Could not load your documents.'));
    }
  }, []);

  const loadSessions = useCallback(async (signal?: AbortSignal) => {
    try {
      setSessions(await listSessions(signal));
      setSessionsError(null);
    } catch (err) {
      if (signal?.aborted) return;
      setSessionsError(errorMessage(err, 'Could not load your chats.'));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadDocuments(controller.signal);
    void loadSessions(controller.signal);
    return () => controller.abort();
  }, [loadDocuments, loadSessions]);

  // Keep the conversation pinned to the latest message / streamed token.
  useEffect(() => {
    const el = bodyRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages, answer]);

  const activeSession = sessions?.find((s) => s.id === activeSessionId) ?? null;

  // References carry only ids + pages; resolve the display name from the loaded
  // library so chips and the viewer show the filename, not a bare id.
  const docNameById = useMemo(
    () => new Map((documents ?? []).map((d) => [d.id, d.filename])),
    [documents],
  );
  // An id the library does not know is a document that has since been deleted -
  // its file (and so the citation) still opens, but there is no name to show.
  // Say that rather than labelling the row with a meaningless "Document".
  const docNameFor = useCallback(
    (id: string) =>
      docNameById.get(id) ??
      (documents ? 'Document removed from your library' : 'Document'),
    [docNameById, documents],
  );

  const startNewChat = () => {
    reset();
    setActiveSessionId(null);
    setMessages([]);
    setMessagesError(null);
    setSelectedDocIds(new Set());
    setComposerError(null);
    setActiveSource(null);
  };

  const confirmDeleteSession = async () => {
    if (!pendingDelete) return;
    const session = pendingDelete;
    setDeleting(true);
    try {
      await deleteSession(session.id);
      setSessions((prev) => prev?.filter((s) => s.id !== session.id) ?? prev);
      if (session.id === activeSessionId) startNewChat();
      showToast({
        variant: 'success',
        title: `"${session.title || 'Untitled chat'}" deleted`,
      });
      setPendingDelete(null);
    } catch (err) {
      showToast({
        variant: 'error',
        title: errorMessage(err, 'Could not delete this chat.'),
      });
    } finally {
      setDeleting(false);
    }
  };

  const loadMessages = useCallback(async (id: string) => {
    setMessages([]);
    setMessagesError(null);
    try {
      setMessages(await getSessionMessages(id));
    } catch (err) {
      setMessagesError(errorMessage(err, 'Could not load this conversation.'));
    }
  }, []);

  const openSession = (id: string) => {
    if (id === activeSessionId) return;
    reset();
    setActiveSessionId(id);
    setActiveSource(null);
    setComposerError(null);
    void loadMessages(id);
  };

  const toggleDoc = (id: string) => {
    setSelectedDocIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  /** Stream one assistant turn and append it on success. */
  const runTurn = useCallback(
    async (documentIds: string[], text: string, sessionId: string) => {
      lastTurn.current = {documentIds, question: text};
      const final = await send({sessionId, documentIds, question: text});
      if (final.error) {
        return; // Left visible via `answer`, with a retry affordance.
      }
      const assistant: ChatMessage = {
        id: final.messageId || `local-a-${localId.current++}`,
        role: 'assistant',
        content: final.content,
        references: final.references,
        trace: final.trace,
        followUps: final.followUps,
        createdAt: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, assistant]);
      reset();
      void loadSessions(); // Pick up a server-assigned title.
    },
    [send, reset, loadSessions],
  );

  const submit = async (raw?: string) => {
    const text = (raw ?? question).trim();
    if (!text || streaming) return;
    setComposerError(null);

    let sessionId = activeSessionId;
    let documentIds: string[];
    if (sessionId && activeSession) {
      documentIds = activeSession.documentIds;
    } else {
      documentIds = [...selectedDocIds];
      try {
        const session = await createSession(documentIds);
        sessionId = session.id;
        setActiveSessionId(session.id);
        setSessions((prev) => (prev ? [session, ...prev] : [session]));
      } catch (err) {
        setComposerError(errorMessage(err, 'Could not start the chat.'));
        return;
      }
    }

    // Only clear the composer when submitting the typed draft; a follow-up chip
    // leaves any in-progress draft untouched.
    if (raw === undefined) setQuestion('');
    const userMessage: ChatMessage = {
      id: `local-u-${localId.current++}`,
      role: 'user',
      content: text,
      references: [],
      createdAt: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, userMessage]);
    await runTurn(documentIds, text, sessionId);
  };

  const retry = () => {
    if (!lastTurn.current || !activeSessionId) return;
    void runTurn(
      lastTurn.current.documentIds,
      lastTurn.current.question,
      activeSessionId,
    );
  };

  const askFollowUp = (text: string) => void submit(text);

  const openSource = (ref: Reference) =>
    setActiveSource(referenceToSource(ref, docNameFor(ref.documentId)));

  const isEmpty = activeSessionId === null && messages.length === 0 && !answer;
  const scopeCount = activeSession
    ? activeSession.documentIds.length
    : selectedDocIds.size;

  return (
    <div className={styles.chat}>
      <SessionsSidebar
        sessions={sessions}
        loadError={sessionsError}
        activeSessionId={activeSessionId}
        onSelect={openSession}
        onNewChat={startNewChat}
        onRetry={() => void loadSessions()}
        onDelete={setPendingDelete}
      />

      <div className={styles.conversation}>
        <header className={styles.header}>
          <Icon name="chat" size={18} />
          <h1 className={styles.headerTitle}>
            {activeSession?.title || 'New chat'}
          </h1>
          <span className={styles.headerMeta}>
            {scopeCount === 0
              ? 'All documents'
              : `${scopeCount} document${scopeCount === 1 ? '' : 's'}`}
          </span>
        </header>

        <div className={styles.body} ref={bodyRef}>
          {messagesError ? (
            <div className={styles.centered} role="alert">
              <p className={styles.status}>{messagesError}</p>
              <button
                className={styles.retryBtn}
                onClick={() => activeSessionId && void loadMessages(activeSessionId)}
              >
                Try again
              </button>
            </div>
          ) : isEmpty ? (
            <div className={styles.emptyWrap}>
              <DocumentPicker
                documents={documents}
                loadError={documentsError}
                selected={selectedDocIds}
                onToggle={toggleDoc}
                onClear={() => setSelectedDocIds(new Set())}
                onRetry={() => void loadDocuments()}
              />
            </div>
          ) : (
            <div className={styles.thread}>
              {messages.map((message, i) => (
                <MessageItem
                  key={message.id}
                  message={message}
                  question={questionBefore(messages, i)}
                  activeReferenceId={activeSource?.referenceId ?? null}
                  docNameFor={docNameFor}
                  onOpenSource={openSource}
                  onAskFollowUp={askFollowUp}
                  followUpsDisabled={streaming}
                />
              ))}
              {answer && (
                <StreamingItem
                  content={answer.content}
                  references={answer.references}
                  question={questionBefore(messages, messages.length)}
                  trace={answer.trace}
                  error={answer.error}
                  streaming={streaming}
                  activeReferenceId={activeSource?.referenceId ?? null}
                  docNameFor={docNameFor}
                  onOpenSource={openSource}
                  onRetry={retry}
                />
              )}
            </div>
          )}
        </div>

        <div className={styles.composer}>
          {composerError && (
            <p className={styles.composerError} role="alert">
              {composerError}
            </p>
          )}
          <div className={styles.composerInner}>
            <textarea
              id="question"
              name="question"
              className={styles.input}
              rows={1}
              placeholder="Ask a question about your documents..."
              value={question}
              aria-label="Ask a question"
              disabled={streaming}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  void submit();
                }
              }}
            />
            <button
              className={styles.sendButton}
              onClick={() => void submit()}
              disabled={!question.trim() || streaming}
              aria-label="Send question"
            >
              <Icon name="send" size={18} />
            </button>
          </div>
        </div>
      </div>

      {activeSource && (
        <aside className={styles.viewerPanel}>
          <PdfViewer
            fileUrl={activeSource.fileUrl}
            title={activeSource.title}
            page={activeSource.page}
            highlight={{
              page: activeSource.page,
              endPage: activeSource.endPage,
              snippet: activeSource.snippet,
            }}
            onPageChange={(page) =>
              setActiveSource((prev) => (prev ? {...prev, page} : prev))
            }
            onClose={() => setActiveSource(null)}
          />
        </aside>
      )}

      {pendingDelete && (
        <ConfirmDialog
          title="Delete chat?"
          message={
            <>
              "{pendingDelete.title || 'Untitled chat'}" will be removed from
              your history. This can't be undone.
            </>
          }
          confirmLabel="Delete"
          busy={deleting}
          onConfirm={() => void confirmDeleteSession()}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}

/** Citations shown before the Sources panel collapses the rest behind a toggle. */
const COLLAPSED_SOURCES = 5;

interface MessageItemProps {
  message: ChatMessage;
  /** The question this answer replies to; evidence is proven against it. */
  question: string;
  activeReferenceId: string | null;
  docNameFor: (documentId: string) => string;
  onOpenSource: (ref: Reference) => void;
  onAskFollowUp: (question: string) => void;
  followUpsDisabled: boolean;
}

function MessageItem({
  message,
  question,
  activeReferenceId,
  docNameFor,
  onOpenSource,
  onAskFollowUp,
  followUpsDisabled,
}: MessageItemProps) {
  if (message.role === 'user') {
    return (
      <div className={styles.userTurn}>
        <div className={styles.userBubble}>{message.content}</div>
      </div>
    );
  }
  return (
    <div className={styles.answer}>
      {message.trace && message.trace.length > 0 && (
        <TracePanel steps={message.trace} streaming={false} />
      )}
      <AnswerMarkdown
        content={message.content}
        references={message.references}
        activeReferenceId={activeReferenceId}
        docNameFor={docNameFor}
        onOpenSource={onOpenSource}
      />
      <SourcesPanel
        references={message.references}
        question={question}
        activeReferenceId={activeReferenceId}
        docNameFor={docNameFor}
        onOpenSource={onOpenSource}
      />
      {message.followUps && message.followUps.length > 0 && (
        <FollowUps
          followUps={message.followUps}
          onAsk={onAskFollowUp}
          disabled={followUpsDisabled}
        />
      )}
    </div>
  );
}

interface StreamingItemProps {
  content: string;
  references: Reference[];
  question: string;
  trace: TraceStep[];
  error: string | null;
  streaming: boolean;
  activeReferenceId: string | null;
  docNameFor: (documentId: string) => string;
  onOpenSource: (ref: Reference) => void;
  onRetry: () => void;
}

function StreamingItem({
  content,
  references,
  question,
  trace,
  error,
  streaming,
  activeReferenceId,
  docNameFor,
  onOpenSource,
  onRetry,
}: StreamingItemProps) {
  return (
    <div className={styles.answer}>
      {trace.length > 0 && <TracePanel steps={trace} streaming={streaming} />}
      <div className={styles.answerLive} aria-live="polite">
        {content && (
          <AnswerMarkdown
            content={content}
            references={references}
            activeReferenceId={activeReferenceId}
            docNameFor={docNameFor}
            onOpenSource={onOpenSource}
            streaming={streaming}
          />
        )}
        {streaming &&
          (content ? (
            <span className={styles.cursor} aria-hidden="true" />
          ) : (
            <span className={styles.thinking}>Thinking...</span>
          ))}
      </div>
      {error && (
        <div className={styles.answerError} role="alert">
          <span>{error}</span>
          <button className={styles.retryBtn} onClick={onRetry}>
            Retry
          </button>
        </div>
      )}
      <SourcesPanel
        references={references}
        question={question}
        activeReferenceId={activeReferenceId}
        // References only arrive with the terminal `done` event, so an empty
        // list mid-stream means "not yet", not "none".
        pending={streaming || error != null}
        docNameFor={docNameFor}
        onOpenSource={onOpenSource}
      />
    </div>
  );
}

interface SourcesPanelProps {
  references: Reference[];
  question: string;
  activeReferenceId: string | null;
  /** While true, an empty list is withheld rather than reported as "none". */
  pending?: boolean;
  docNameFor: (documentId: string) => string;
  onOpenSource: (ref: Reference) => void;
}

/**
 * Where an answer came from: one row per citation, naming the document and the
 * cited page, opening the PDF there when clicked. The row for the citation
 * currently open in the viewer is marked and scrolled into view, so clicking an
 * inline chip in the answer also points at its source here.
 */
function SourcesPanel({
  references,
  question,
  activeReferenceId,
  pending,
  docNameFor,
  onOpenSource,
}: SourcesPanelProps) {
  const activeRowRef = useRef<HTMLButtonElement>(null);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    activeRowRef.current?.scrollIntoView({block: 'nearest'});
  }, [activeReferenceId]);

  if (references.length === 0) {
    if (pending) {
      return null;
    }
    return (
      <div className={styles.sources}>
        <div className={styles.sourcesLabel}>
          <Icon name="sources" size={14} />
          Sources
        </div>
        <p className={styles.sourcesEmpty}>
          No sources - this answer is not backed by a cited page.
        </p>
      </div>
    );
  }

  const unique = distinctSources(references);
  const {references: n, documents: m} = summarizeReferences(unique);
  // Proven matches lead - the source a reader can verify is the first one they
  // see - then documents group together in page order so the list scans.
  const rows = unique
    .map((ref) => {
      const name = ref.documentName || docNameFor(ref.documentId);
      return {ref, name, evidence: sourceEvidence(ref, name, question)};
    })
    .sort(
      (a, b) =>
        Number(!a.evidence) - Number(!b.evidence) ||
        a.name.localeCompare(b.name) ||
        a.ref.page - b.ref.page,
    );

  // A long tail of citations buries the answer, so collapse it - but never hide
  // the one the reader just opened from the answer.
  const activeIndex = rows.findIndex((row) => row.ref.id === activeReferenceId);
  const showAll = expanded || activeIndex >= COLLAPSED_SOURCES;
  const visible = showAll ? rows : rows.slice(0, COLLAPSED_SOURCES);

  return (
    <div className={styles.sources}>
      <div className={styles.sourcesLabel}>
        <Icon name="sources" size={14} />
        Sources: {n} citation{n === 1 ? '' : 's'} · {m} document
        {m === 1 ? '' : 's'}
      </div>
      <ul className={styles.sourceList}>
        {visible.map(({ref, name, evidence}) => {
          const active = ref.id === activeReferenceId;
          return (
            <li key={ref.id}>
              <button
                ref={active ? activeRowRef : undefined}
                className={active ? styles.sourceRowActive : styles.sourceRow}
                onClick={() => onOpenSource(ref)}
                title={ref.snippet}
                aria-current={active ? 'true' : undefined}
                aria-label={`Open ${name}, ${ref.label}`}
              >
                <span className={styles.sourceHead}>
                  <span className={styles.sourceName}>{name}</span>
                  <span className={styles.sourcePage}>{ref.label}</span>
                </span>
                {evidence && (
                  <span className={styles.sourceEvidence}>
                    <Icon name="check" size={11} />
                    <span className={styles.sourceEvidenceText}>
                      {evidenceLabel(evidence)}
                    </span>
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ul>
      {rows.length > COLLAPSED_SOURCES && (
        <button
          className={styles.sourcesMore}
          onClick={() => setExpanded(!showAll)}
          aria-expanded={showAll}
        >
          {showAll ? 'Show fewer' : `Show all ${rows.length} sources`}
        </button>
      )}
    </div>
  );
}

function errorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return err.message;
  return fallback;
}
