/**
 * Empty-state document scope picker: lets the user choose which of their
 * documents a new question is scoped to, or leave it unscoped (search all).
 */
import {EmptyState} from '../components/EmptyState';
import {Icon} from '../components/Icon';
import {DocumentsSkeleton} from '../components/Skeleton';
import type {Document} from '../api';
import styles from './DocumentPicker.module.css';

interface DocumentPickerProps {
  /** Loaded documents, or null while loading. */
  documents: Document[] | null;
  loadError: string | null;
  selected: ReadonlySet<string>;
  onToggle: (id: string) => void;
  onClear: () => void;
  onRetry: () => void;
}

export function DocumentPicker({
  documents,
  loadError,
  selected,
  onToggle,
  onClear,
  onRetry,
}: DocumentPickerProps) {
  if (loadError && documents === null) {
    return (
      <EmptyState
        icon="library"
        title="Couldn't load your documents"
        description={loadError}
        action={
          <button className={styles.retry} onClick={onRetry}>
            Try again
          </button>
        }
      />
    );
  }

  if (documents === null) {
    return <DocumentsSkeleton />;
  }

  if (documents.length === 0) {
    return (
      <EmptyState
        icon="library"
        title="No documents yet"
        description="Upload PDFs or Word documents in your Library first, then come back to ask questions grounded in them."
      />
    );
  }

  const count = selected.size;
  return (
    <div className={styles.picker}>
      <div className={styles.intro}>
        <div className={styles.introIcon}>
          <Icon name="chat" size={24} />
        </div>
        <h2 className={styles.title}>Select documents to explore</h2>
        <p className={styles.subtitle}>
          Scope your question to specific documents, or leave all unselected to
          search across everything. Answers cite the exact pages they draw from.
        </p>
      </div>

      <div className={styles.scopeBar}>
        <span className={styles.scopeLabel}>
          {count === 0
            ? 'Searching all documents'
            : `${count} document${count === 1 ? '' : 's'} selected`}
        </span>
        {count > 0 && (
          <button className={styles.clear} onClick={onClear}>
            Clear
          </button>
        )}
      </div>

      <ul className={styles.list} aria-label="Documents to scope the question to">
        {documents.map((doc) => {
          const disabled = doc.status !== 'ready';
          const isSelected = selected.has(doc.id);
          return (
            <li key={doc.id}>
              <label
                className={
                  isSelected ? styles.itemSelected : styles.item
                }
                data-disabled={disabled || undefined}
              >
                <input
                  type="checkbox"
                  checked={isSelected}
                  disabled={disabled}
                  onChange={() => onToggle(doc.id)}
                  aria-label={`Scope to ${doc.filename}`}
                />
                <Icon name="file" size={16} />
                <span className={styles.itemName}>{doc.filename}</span>
                <span className={styles.itemMeta}>
                  {disabled
                    ? statusHint(doc.status)
                    : doc.pageCount != null
                      ? `${doc.pageCount} pages`
                      : ''}
                </span>
              </label>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Why a non-ready document can't be scoped yet. */
function statusHint(status: Document['status']): string {
  switch (status) {
    case 'failed':
      return 'Failed';
    case 'uploading':
      return 'Uploading...';
    default:
      return 'Indexing...';
  }
}
