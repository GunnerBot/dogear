/**
 * Left sidebar listing the user's chat sessions. Selecting one loads its
 * history; "New chat" starts a fresh, unscoped conversation.
 */
import {Icon} from '../components/Icon';
import {SessionsSkeleton} from '../components/Skeleton';
import type {Session} from '../api';
import styles from './SessionsSidebar.module.css';

interface SessionsSidebarProps {
  /** Sessions newest-first, or null while loading. */
  sessions: Session[] | null;
  loadError: string | null;
  activeSessionId: string | null;
  onSelect: (id: string) => void;
  onNewChat: () => void;
  onRetry: () => void;
  onDelete: (session: Session) => void;
}

export function SessionsSidebar({
  sessions,
  loadError,
  activeSessionId,
  onSelect,
  onNewChat,
  onRetry,
  onDelete,
}: SessionsSidebarProps) {
  return (
    <nav className={styles.sidebar} aria-label="Chat sessions">
      <button className={styles.newChat} onClick={onNewChat}>
        <Icon name="chat" size={16} />
        New chat
      </button>

      <div className={styles.list}>{renderList()}</div>
    </nav>
  );

  function renderList() {
    if (loadError && sessions === null) {
      return (
        <div className={styles.status} role="alert">
          <p>{loadError}</p>
          <button className={styles.retry} onClick={onRetry}>
            Try again
          </button>
        </div>
      );
    }
    if (sessions === null) {
      return <SessionsSkeleton />;
    }
    if (sessions.length === 0) {
      return <p className={styles.status}>No conversations yet.</p>;
    }
    return (
      <ul className={styles.items}>
        {sessions.map((session) => (
          <li
            key={session.id}
            className={
              session.id === activeSessionId ? styles.rowActive : styles.row
            }
          >
            <button
              className={styles.item}
              onClick={() => onSelect(session.id)}
              aria-current={session.id === activeSessionId ? 'true' : undefined}
            >
              <span className={styles.itemTitle}>
                {session.title || 'Untitled chat'}
              </span>
              <span className={styles.itemMeta}>
                {session.documentIds.length > 0
                  ? `${session.documentIds.length} doc${
                      session.documentIds.length === 1 ? '' : 's'
                    }`
                  : 'All documents'}
              </span>
            </button>
            <button
              type="button"
              className={styles.deleteBtn}
              aria-label={`Delete ${session.title || 'Untitled chat'}`}
              onClick={() => onDelete(session)}
            >
              <Icon name="trash" size={15} />
            </button>
          </li>
        ))}
      </ul>
    );
  }
}
