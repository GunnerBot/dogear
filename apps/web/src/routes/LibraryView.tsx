/**
 * Library screen: the tenant's document manager.
 *
 * Lists documents from the API, uploads PDFs and Word docs (drag-drop or picker), and polls
 * while anything is still indexing so rows flip to ready/failed on their own.
 * Search, a list/grid toggle, and bulk-select checkboxes are client-side.
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
} from 'react';
import {
  ApiError,
  deleteDocument,
  listDocuments,
  uploadDocument,
  type Document,
} from '../api';
import {Button} from '../components/Button';
import {ConfirmDialog} from '../components/ConfirmDialog';
import {DocumentOutline} from '../components/DocumentOutline';
import {EmptyState} from '../components/EmptyState';
import {Icon} from '../components/Icon';
import {LibrarySkeleton} from '../components/Skeleton';
import {useToast} from '../components/toast-context';
import {UploadPanel} from '../components/UploadPanel';
import {
  detectCompletions,
  filterDocuments,
  hasIndexing,
  removeDocuments,
} from './library';
import {
  partitionUploads,
  updateUpload,
  uploadsAllSucceeded,
  UPLOAD_ACCEPT,
  type UploadItem,
} from './upload';
import styles from './LibraryView.module.css';

/** How often to refetch while a document is still indexing. */
const POLL_INTERVAL_MS = 3000;

type ViewMode = 'list' | 'grid';

export function LibraryView() {
  const [docs, setDocs] = useState<Document[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [view, setView] = useState<ViewMode>('list');
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [dragging, setDragging] = useState(false);
  // One entry per file in the current byte-upload phase; drives the progress
  // panel. Cleared once the user dismisses it (uploads finish into the list).
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const uploading = uploads.some((u) => u.status === 'uploading');
  // Docs awaiting a delete confirmation (1 for a row action, N for bulk), and
  // whether the confirmed delete is currently running.
  const [pendingDelete, setPendingDelete] = useState<Document[] | null>(null);
  const [deleting, setDeleting] = useState(false);
  // The document whose outline overlay is open, if any.
  const [outlineDoc, setOutlineDoc] = useState<Document | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const showToast = useToast();
  // Last list seen from the server, to diff statuses across polls for the
  // completion toasts. Null until the first successful load, so nothing fires
  // for docs that were already settled when the screen opened.
  const prevDocsRef = useRef<Document[] | null>(null);

  /** Fetch the list. Returns whether it succeeded (drives poll continuation). */
  const load = useCallback(
    async (signal?: AbortSignal): Promise<boolean> => {
      try {
        const next = await listDocuments(signal);
        for (const done of detectCompletions(prevDocsRef.current, next)) {
          showToast(
            done.to === 'ready'
              ? {variant: 'success', title: `"${done.filename}" is ready to query`}
              : {variant: 'error', title: `Couldn't index "${done.filename}"`},
          );
        }
        prevDocsRef.current = next;
        setDocs(next);
        setLoadError(null);
        return true;
      } catch (err) {
        if (signal?.aborted) return false;
        setLoadError(errorMessage(err, 'Could not load documents.'));
        return false;
      }
    },
    [showToast],
  );

  // Initial load.
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  // Poll only while something is indexing; the effect re-runs when that flips,
  // and simply doesn't re-arm the interval once everything is settled.
  const polling = docs !== null && hasIndexing(docs);
  useEffect(() => {
    if (!polling) return;
    const id = setInterval(() => void load(), POLL_INTERVAL_MS);
    return () => clearInterval(id);
  }, [polling, load]);

  const uploadFiles = useCallback(async (files: FileList | File[]) => {
    const {accepted, rejected} = partitionUploads(Array.from(files));
    if (accepted.length === 0) {
      setUploadError('Only PDF and Word (.docx) files can be uploaded.');
      return;
    }
    setUploadError(
      rejected.length === 0
        ? null
        : `Skipped ${rejected.length} unsupported ${
            rejected.length === 1 ? 'file' : 'files'
          }. Only PDF and Word (.docx) files can be uploaded.`,
    );
    const items: UploadItem[] = accepted.map((f) => ({
      id: crypto.randomUUID(),
      name: f.name,
      percent: 0,
      status: 'uploading',
    }));
    setUploads((prev) => [...prev, ...items]);

    // Upload each file in parallel with live progress. As one finishes it drops
    // into the list as indexing; polling flips it to ready/failed from there.
    await Promise.all(
      accepted.map((file, i) =>
        uploadDocument(file, {
          onProgress: ({percent}) =>
            setUploads((prev) => updateUpload(prev, items[i].id, {percent})),
        })
          .then((doc) => {
            setUploads((prev) =>
              updateUpload(prev, items[i].id, {percent: 100, status: 'done'}),
            );
            setDocs((prev) => [doc, ...(prev ?? [])]);
          })
          .catch((err) =>
            setUploads((prev) =>
              updateUpload(prev, items[i].id, {
                status: 'error',
                error: errorMessage(err, 'Upload failed. Please try again.'),
              }),
            ),
          ),
      ),
    );
  }, []);

  // Auto-dismiss the progress panel a beat after every file uploads cleanly, so
  // the 100% state is seen; a failed upload keeps it open until dismissed.
  useEffect(() => {
    if (uploads.length > 0 && uploadsAllSucceeded(uploads)) {
      const id = setTimeout(() => setUploads([]), 1200);
      return () => clearTimeout(id);
    }
  }, [uploads]);

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    if (event.dataTransfer.files.length > 0) {
      void uploadFiles(event.dataTransfer.files);
    }
  };

  const filtered = useMemo(
    () => (docs ? filterDocuments(docs, query) : []),
    [docs, query],
  );
  const indexingCount = docs?.filter((d) => d.status === 'indexing').length ?? 0;

  const toggleOne = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const allVisibleSelected =
    filtered.length > 0 && filtered.every((d) => selected.has(d.id));
  const toggleAll = () => {
    setSelected((prev) => {
      if (filtered.every((d) => prev.has(d.id))) {
        const next = new Set(prev);
        filtered.forEach((d) => next.delete(d.id));
        return next;
      }
      return new Set([...prev, ...filtered.map((d) => d.id)]);
    });
  };

  const requestDelete = (docs: Document[]) => {
    if (docs.length > 0) setPendingDelete(docs);
  };
  const requestDeleteSelected = () => {
    if (!docs) return;
    requestDelete(docs.filter((d) => selected.has(d.id)));
  };

  const confirmDelete = async () => {
    if (!pendingDelete) return;
    setDeleting(true);
    const results = await Promise.allSettled(
      pendingDelete.map((d) => deleteDocument(d.id)),
    );
    const deleted = new Set<string>();
    results.forEach((r, i) => {
      if (r.status === 'fulfilled') deleted.add(pendingDelete[i].id);
    });
    if (deleted.size > 0) {
      setDocs((prev) => (prev ? removeDocuments(prev, deleted) : prev));
      setSelected((prev) => {
        const next = new Set(prev);
        deleted.forEach((id) => next.delete(id));
        return next;
      });
      showToast({variant: 'success', title: deletedTitle(pendingDelete, deleted)});
    }
    const failures = pendingDelete.length - deleted.size;
    if (failures > 0) {
      showToast({
        variant: 'error',
        title:
          failures === 1 && pendingDelete.length === 1
            ? `Couldn't delete "${pendingDelete[0].filename}"`
            : `Couldn't delete ${failures} document${failures === 1 ? '' : 's'}`,
      });
    }
    setDeleting(false);
    setPendingDelete(null);
  };

  const chooseFiles = () => fileInputRef.current?.click();

  return (
    <div className={styles.library}>
      <header className={styles.header}>
        <div>
          <h1 className={styles.heading}>Library</h1>
          <p className={styles.subheading}>Documents you can question and cite</p>
        </div>
        <div className={styles.headerActions}>
          <Button variant="primary" onClick={chooseFiles} disabled={uploading}>
            <Icon name="upload" size={16} />
            {uploading ? 'Uploading...' : 'Upload documents'}
          </Button>
        </div>
      </header>

      {docs && docs.length > 0 && (
        <div className={styles.toolbar}>
          <div className={styles.search}>
            <Icon name="search" size={16} />
            <input
              type="search"
              className={styles.searchInput}
              placeholder="Search documents"
              aria-label="Search documents"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <div className={styles.viewToggle} role="group" aria-label="View mode">
            <button
              type="button"
              className={view === 'list' ? styles.toggleActive : styles.toggle}
              aria-pressed={view === 'list'}
              aria-label="List view"
              onClick={() => setView('list')}
            >
              <Icon name="list" size={16} />
            </button>
            <button
              type="button"
              className={view === 'grid' ? styles.toggleActive : styles.toggle}
              aria-pressed={view === 'grid'}
              aria-label="Grid view"
              onClick={() => setView('grid')}
            >
              <Icon name="grid" size={16} />
            </button>
          </div>
        </div>
      )}

      {selected.size > 0 && (
        <div className={styles.bulkBar} role="status">
          <span>{selected.size} selected</span>
          <div className={styles.bulkActions}>
            <Button variant="ghost" onClick={requestDeleteSelected}>
              <Icon name="trash" size={16} />
              Delete
            </Button>
            <Button variant="ghost" onClick={() => setSelected(new Set())}>
              Clear selection
            </Button>
          </div>
        </div>
      )}

      {uploadError && (
        <p className={styles.uploadError} role="alert">
          {uploadError}
        </p>
      )}

      <div
        className={dragging ? styles.contentDragging : styles.content}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
      >
        {indexingCount > 0 && <IndexingNote count={indexingCount} />}
        {renderBody({
          docs,
          filtered,
          loadError,
          query,
          view,
          selected,
          allVisibleSelected,
          dragging,
          onRetry: () => void load(),
          onChooseFiles: chooseFiles,
          onToggleOne: toggleOne,
          onToggleAll: toggleAll,
          onRequestDelete: (doc) => requestDelete([doc]),
          onOpenOutline: setOutlineDoc,
        })}
      </div>

      <input
        ref={fileInputRef}
        id="file-upload"
        name="file-upload"
        type="file"
        accept={UPLOAD_ACCEPT}
        multiple
        hidden
        onChange={(e) => {
          if (e.target.files) void uploadFiles(e.target.files);
          e.target.value = '';
        }}
      />

      {outlineDoc && (
        <DocumentOutline
          document={outlineDoc}
          onClose={() => setOutlineDoc(null)}
        />
      )}

      {uploads.length > 0 && (
        <UploadPanel items={uploads} onDismiss={() => setUploads([])} />
      )}

      {pendingDelete && (
        <ConfirmDialog
          title={
            pendingDelete.length === 1
              ? 'Delete document?'
              : `Delete ${pendingDelete.length} documents?`
          }
          message={
            pendingDelete.length === 1 ? (
              <>
                "{pendingDelete[0].filename}" will be removed from your library.
                Existing citations to it still open.
              </>
            ) : (
              <>
                These {pendingDelete.length} documents will be removed from your
                library. Existing citations to them still open.
              </>
            )
          }
          confirmLabel="Delete"
          busy={deleting}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}

/** Toast title after a successful (possibly partial) delete. */
function deletedTitle(requested: Document[], deleted: ReadonlySet<string>): string {
  if (deleted.size === 1) {
    const doc = requested.find((d) => deleted.has(d.id));
    return `"${doc?.filename}" deleted`;
  }
  return `${deleted.size} documents deleted`;
}

interface BodyProps {
  docs: Document[] | null;
  filtered: Document[];
  loadError: string | null;
  query: string;
  view: ViewMode;
  selected: ReadonlySet<string>;
  allVisibleSelected: boolean;
  dragging: boolean;
  onRetry: () => void;
  onChooseFiles: () => void;
  onToggleOne: (id: string) => void;
  onToggleAll: () => void;
  onRequestDelete: (doc: Document) => void;
  onOpenOutline: (doc: Document) => void;
}

function renderBody(props: BodyProps) {
  const {docs, filtered, loadError, query} = props;

  if (loadError && docs === null) {
    return (
      <EmptyState
        icon="file"
        title="Couldn't load your library"
        description={loadError}
        action={
          <Button variant="secondary" onClick={props.onRetry}>
            Try again
          </Button>
        }
      />
    );
  }

  if (docs === null) {
    return <LibrarySkeleton />;
  }

  if (docs.length === 0) {
    return (
      <div className={props.dragging ? styles.dropzoneActive : styles.dropzone}>
        <EmptyState
          icon="upload"
          active={props.dragging}
          title={props.dragging ? 'Drop to upload' : 'Upload documents to get started'}
          description="Add PDFs or Word documents to your library, or drop them anywhere here. Scanned PDFs are OCR'd automatically. Once processed, you can ask questions and jump straight to the cited pages."
          action={
            <Button variant="secondary" onClick={props.onChooseFiles}>
              Choose files
            </Button>
          }
        />
      </div>
    );
  }

  if (filtered.length === 0) {
    return (
      <p className={styles.status}>No documents match "{query.trim()}".</p>
    );
  }

  return props.view === 'list' ? (
    <DocumentTable {...props} />
  ) : (
    <DocumentGrid {...props} />
  );
}

function DocumentTable(props: BodyProps) {
  const {filtered, selected, allVisibleSelected} = props;
  const selectAllRef = useRef<HTMLInputElement>(null);
  const someSelected = filtered.some((d) => selected.has(d.id));
  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = someSelected && !allVisibleSelected;
    }
  }, [someSelected, allVisibleSelected]);

  return (
    <table className={styles.table}>
      <thead>
        <tr>
          <th scope="col" className={styles.checkCol}>
            <input
              ref={selectAllRef}
              type="checkbox"
              aria-label="Select all documents"
              checked={allVisibleSelected}
              onChange={props.onToggleAll}
            />
          </th>
          <th scope="col">Name</th>
          <th scope="col">Pages</th>
          <th scope="col">Uploaded</th>
          <th scope="col">Status</th>
          <th scope="col" className={styles.actionCol}>
            <span className={styles.srOnly}>Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {filtered.map((doc) => (
          <tr
            key={doc.id}
            className={selected.has(doc.id) ? styles.rowSelected : undefined}
          >
            <td className={styles.checkCol}>
              <input
                type="checkbox"
                aria-label={`Select ${doc.filename}`}
                checked={selected.has(doc.id)}
                onChange={() => props.onToggleOne(doc.id)}
              />
            </td>
            <th scope="row" className={styles.nameCell}>
              {/* The flex row lives on this wrapper, not on the cell: flexing
                  the cell itself drops it out of table layout, so it stops
                  stretching to the row height and its border-bottom draws
                  several pixels above every sibling cell's. */}
              <span className={styles.nameCellInner}>
                <Icon name="file" size={16} />
                <button
                  type="button"
                  className={styles.name}
                  title={`View outline of ${doc.filename}`}
                  onClick={() => props.onOpenOutline(doc)}
                >
                  {doc.filename}
                </button>
              </span>
            </th>
            <td>{doc.pageCount ?? '-'}</td>
            <td>{formatDate(doc.createdAt)}</td>
            <td>
              <StatusBadge status={doc.status} />
            </td>
            <td className={styles.actionCol}>
              <div className={styles.rowActions}>
                <button
                  type="button"
                  className={styles.actionBtn}
                  aria-label={`View outline of ${doc.filename}`}
                  onClick={() => props.onOpenOutline(doc)}
                >
                  <Icon name="outline" size={16} />
                </button>
                <button
                  type="button"
                  className={styles.deleteBtn}
                  aria-label={`Delete ${doc.filename}`}
                  onClick={() => props.onRequestDelete(doc)}
                >
                  <Icon name="trash" size={16} />
                </button>
              </div>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function DocumentGrid(props: BodyProps) {
  const {filtered, selected} = props;
  return (
    <ul className={styles.grid}>
      {filtered.map((doc) => (
        <li
          key={doc.id}
          className={selected.has(doc.id) ? styles.cardSelected : styles.card}
        >
          <div className={styles.cardHead}>
            <input
              type="checkbox"
              aria-label={`Select ${doc.filename}`}
              checked={selected.has(doc.id)}
              onChange={() => props.onToggleOne(doc.id)}
            />
            <div className={styles.cardHeadEnd}>
              <StatusBadge status={doc.status} />
              <button
                type="button"
                className={styles.actionBtn}
                aria-label={`View outline of ${doc.filename}`}
                onClick={() => props.onOpenOutline(doc)}
              >
                <Icon name="outline" size={16} />
              </button>
              <button
                type="button"
                className={styles.deleteBtn}
                aria-label={`Delete ${doc.filename}`}
                onClick={() => props.onRequestDelete(doc)}
              >
                <Icon name="trash" size={16} />
              </button>
            </div>
          </div>
          <Icon name="file" size={28} />
          <button
            type="button"
            className={styles.cardName}
            title={`View outline of ${doc.filename}`}
            onClick={() => props.onOpenOutline(doc)}
          >
            {doc.filename}
          </button>
          <span className={styles.cardMeta}>
            {doc.pageCount != null ? `${doc.pageCount} pages` : 'Pages pending'} ·{' '}
            {formatDate(doc.createdAt)}
          </span>
        </li>
      ))}
    </ul>
  );
}

const STATUS_LABEL: Record<Document['status'], string> = {
  uploading: 'Uploading',
  indexing: 'Indexing',
  ready: 'Ready',
  failed: 'Failed',
};

function StatusBadge({status}: {status: Document['status']}) {
  const working = status === 'indexing' || status === 'uploading';
  return (
    <span className={`${styles.badge} ${styles[`badge_${status}`]}`}>
      {working && <span className={styles.badgeBar} aria-hidden="true" />}
      {STATUS_LABEL[status]}
    </span>
  );
}

/**
 * A calm, honest indexing banner: the server indexes in the background with no
 * progress to report, so we reassure rather than fake a percentage.
 */
function IndexingNote({count}: {count: number}) {
  return (
    <div className={styles.indexingNote} role="status">
      <span className={styles.indexingBar} aria-hidden="true" />
      <span>
        {count === 1 ? 'Indexing your document' : `Indexing ${count} documents`} -
        this can take up to a couple of minutes for large files. You can keep
        working.
      </span>
    </div>
  );
}

const DATE_FMT = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium'});

function formatDate(iso: string): string {
  if (!iso) return '-';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '-' : DATE_FMT.format(date);
}

function errorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return err.message;
  return fallback;
}
