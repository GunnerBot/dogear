/**
 * Document outline: a PageIndex-style table of contents for one document.
 *
 * A full-screen split overlay - the collapsible section tree on the left, the
 * reused `PdfViewer` on the right. Clicking a section previews its page range in
 * the viewer (reusing the same page jump the citation chips use). Opened from
 * the Library; the parent renders it only while a document is chosen.
 */
import {useCallback, useEffect, useState} from 'react';
import {
  ApiError,
  documentFileUrl,
  getDocumentTree,
  pageLabel,
  type Document,
  type DocumentTreeNode,
} from '../api';
import {Icon} from './Icon';
import {PdfViewer} from './PdfViewer';
import styles from './DocumentOutline.module.css';

interface DocumentOutlineProps {
  document: Document;
  onClose: () => void;
}

type LoadState =
  | {status: 'loading'}
  | {status: 'error'; message: string}
  | {status: 'ready'; nodes: DocumentTreeNode[]};

export function DocumentOutline({document: doc, onClose}: DocumentOutlineProps) {
  // A tree only exists once indexing finishes; skip the fetch otherwise.
  const indexed = doc.status === 'ready';
  const [state, setState] = useState<LoadState>({status: 'loading'});
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  const [active, setActive] = useState<DocumentTreeNode | null>(null);
  const [page, setPage] = useState(1);

  const load = useCallback(
    (signal?: AbortSignal) => {
      if (!indexed) return;
      setState({status: 'loading'});
      getDocumentTree(doc.id, signal)
        .then((nodes) => {
          setState({status: 'ready', nodes});
          // Open the top-level sections so the shape is visible at a glance.
          setExpanded(new Set(nodes.filter((n) => n.children.length).map((n) => n.id)));
        })
        .catch((err) => {
          if (signal?.aborted) return;
          setState({status: 'error', message: errorMessage(err)});
        });
    },
    [doc.id, indexed],
  );

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  const toggle = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });

  const select = (node: DocumentTreeNode) => {
    setActive(node);
    setPage(node.startPage);
  };

  return (
    <div className={styles.backdrop} onClick={onClose}>
      <section
        className={styles.shell}
        role="dialog"
        aria-modal="true"
        aria-label={`Outline of ${doc.filename}`}
        data-active={active ? '' : undefined}
        onClick={(e) => e.stopPropagation()}
      >
        <aside className={styles.outlinePane}>
          <header className={styles.head}>
            <span className={styles.headIcon} aria-hidden="true">
              <Icon name="outline" size={18} />
            </span>
            <div className={styles.headText}>
              <h2 className={styles.title} title={doc.filename}>
                {doc.filename}
              </h2>
              <p className={styles.subtitle}>Document outline</p>
            </div>
            <button
              type="button"
              className={styles.closeBtn}
              onClick={onClose}
              aria-label="Close outline"
              title="Close"
            >
              <Icon name="close" size={18} />
            </button>
          </header>

          <div className={styles.body}>
            {renderOutline({
              indexed,
              status: doc.status,
              state,
              expanded,
              activeId: active?.id ?? null,
              onToggle: toggle,
              onSelect: select,
              onRetry: () => load(),
            })}
          </div>
        </aside>

        <div className={styles.viewerPane}>
          {active ? (
            <PdfViewer
              fileUrl={documentFileUrl(doc.id)}
              title={active.title || doc.filename}
              page={page}
              highlight={{page: active.startPage, endPage: active.endPage}}
              onPageChange={setPage}
              onClose={() => setActive(null)}
            />
          ) : (
            <div className={styles.viewerHint}>
              <Icon name="outline" size={28} />
              <p>Select a section to preview its pages.</p>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}

interface OutlineProps {
  indexed: boolean;
  status: Document['status'];
  state: LoadState;
  expanded: ReadonlySet<string>;
  activeId: string | null;
  onToggle: (id: string) => void;
  onSelect: (node: DocumentTreeNode) => void;
  onRetry: () => void;
}

function renderOutline(props: OutlineProps) {
  const {indexed, status, state} = props;

  if (!indexed) {
    return (
      <div className={styles.note}>
        <Icon name={status === 'failed' ? 'alert' : 'file'} size={22} />
        <p className={styles.noteTitle}>
          {status === 'failed'
            ? 'Indexing failed for this document'
            : 'Structure is on its way'}
        </p>
        <p className={styles.noteBody}>
          {status === 'failed'
            ? 'Re-upload the document to build its outline.'
            : 'The outline is available once indexing finishes - usually a couple of minutes.'}
        </p>
      </div>
    );
  }

  if (state.status === 'loading') {
    return (
      <ul className={styles.tree} aria-hidden="true">
        {[68, 82, 55, 74, 61].map((w, i) => (
          <li key={i} className={styles.skeletonRow} style={{width: `${w}%`}} />
        ))}
      </ul>
    );
  }

  if (state.status === 'error') {
    return (
      <div className={styles.note}>
        <Icon name="alert" size={22} />
        <p className={styles.noteTitle}>Couldn't load the outline</p>
        <p className={styles.noteBody}>{state.message}</p>
        <button type="button" className={styles.retry} onClick={props.onRetry}>
          Try again
        </button>
      </div>
    );
  }

  if (state.nodes.length === 0) {
    return (
      <div className={styles.note}>
        <Icon name="outline" size={22} />
        <p className={styles.noteTitle}>No structure detected</p>
        <p className={styles.noteBody}>
          This document was indexed without a section hierarchy.
        </p>
      </div>
    );
  }

  return (
    <ul className={styles.tree}>
      {state.nodes.map((node) => (
        <OutlineNode
          key={node.id}
          node={node}
          expanded={props.expanded}
          activeId={props.activeId}
          onToggle={props.onToggle}
          onSelect={props.onSelect}
        />
      ))}
    </ul>
  );
}

interface OutlineNodeProps {
  node: DocumentTreeNode;
  expanded: ReadonlySet<string>;
  activeId: string | null;
  onToggle: (id: string) => void;
  onSelect: (node: DocumentTreeNode) => void;
}

function OutlineNode({
  node,
  expanded,
  activeId,
  onToggle,
  onSelect,
}: OutlineNodeProps) {
  const hasChildren = node.children.length > 0;
  const isOpen = expanded.has(node.id);
  const isActive = node.id === activeId;

  return (
    <li className={styles.node}>
      <div className={isActive ? styles.rowActive : styles.row}>
        {hasChildren ? (
          <button
            type="button"
            className={isOpen ? styles.chevronOpen : styles.chevron}
            aria-label={isOpen ? 'Collapse section' : 'Expand section'}
            aria-expanded={isOpen}
            onClick={() => onToggle(node.id)}
          >
            <Icon name="chevron" size={14} />
          </button>
        ) : (
          <span className={styles.leafDot} aria-hidden="true" />
        )}
        <button
          type="button"
          className={styles.rowMain}
          title={node.summary || undefined}
          aria-current={isActive || undefined}
          onClick={() => onSelect(node)}
        >
          <span className={styles.rowTitle}>{node.title || 'Untitled section'}</span>
          <span className={styles.range}>
            {pageLabel(node.startPage, node.endPage)}
          </span>
        </button>
      </div>
      {isActive && node.summary && (
        <p className={styles.summary}>{node.summary}</p>
      )}
      {hasChildren && isOpen && (
        <ul className={styles.children}>
          {node.children.map((child) => (
            <OutlineNode
              key={child.id}
              node={child}
              expanded={expanded}
              activeId={activeId}
              onToggle={onToggle}
              onSelect={onSelect}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  return 'Something went wrong. Please try again.';
}
