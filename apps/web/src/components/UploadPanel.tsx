/**
 * Upload progress modal. Shows a live percentage bar per file while its bytes
 * stream to the server, then a settled (uploaded / failed) state. Once a file
 * uploads it enters server-side indexing, which the Library rows report - so
 * this dialog covers only the byte-upload phase and auto-dismisses when done.
 *
 * A native modal here (not `window.confirm`) keeps it keyboard-usable: Escape or
 * the backdrop dismisses it, and progress is announced via an aria-live region.
 */
import {useEffect, useId} from 'react';
import {Button} from './Button';
import {Icon} from './Icon';
import {uploadsSettled} from '../routes/upload';
import type {UploadItem} from '../routes/upload';
import styles from './UploadPanel.module.css';

interface UploadPanelProps {
  items: UploadItem[];
  /** Hide the panel. Uploads already in flight keep running in the background. */
  onDismiss: () => void;
}

export function UploadPanel({items, onDismiss}: UploadPanelProps) {
  const titleId = useId();
  const settled = uploadsSettled(items);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onDismiss();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onDismiss]);

  const title =
    items.length === 1 ? 'Uploading document' : `Uploading ${items.length} documents`;

  return (
    <div className={styles.backdrop} onClick={onDismiss}>
      <div
        className={styles.dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(e) => e.stopPropagation()}
      >
        <h2 id={titleId} className={styles.title}>
          {title}
        </h2>
        <p className={styles.hint}>Keep this page open until the upload finishes.</p>

        <ul className={styles.list}>
          {items.map((item) => (
            <UploadRow key={item.id} item={item} />
          ))}
        </ul>

        {settled && (
          <div className={styles.actions}>
            <Button variant="primary" autoFocus onClick={onDismiss}>
              Done
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

function UploadRow({item}: {item: UploadItem}) {
  return (
    <li className={styles.row}>
      <div className={styles.rowHead}>
        <span className={styles.name} title={item.name}>
          {item.name}
        </span>
        <span className={styles.value}>{valueLabel(item)}</span>
      </div>

      {item.status === 'error' ? (
        <p className={styles.error}>
          <Icon name="alert" size={14} />
          {item.error ?? 'Upload failed.'}
        </p>
      ) : (
        <div
          className={styles.track}
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={item.percent}
          aria-label={`Uploading "${item.name}"`}
        >
          <div
            className={item.status === 'done' ? styles.fillDone : styles.fill}
            style={{width: `${item.percent}%`}}
          />
        </div>
      )}

      {item.status === 'done' && (
        <p className={styles.indexingNote}>
          Uploaded. Indexing now - this can take up to a couple of minutes for
          large files.
        </p>
      )}

      {/* Politely announce progress for screen readers without visual noise. */}
      <span className={styles.srOnly} role="status" aria-live="polite">
        {srStatus(item)}
      </span>
    </li>
  );
}

function valueLabel(item: UploadItem): string {
  if (item.status === 'error') return 'Failed';
  if (item.status === 'done') return 'Indexing';
  return `${item.percent}%`;
}

function srStatus(item: UploadItem): string {
  if (item.status === 'error') return `"${item.name}" failed to upload.`;
  if (item.status === 'done') return `"${item.name}" uploaded, now indexing.`;
  return `Uploading "${item.name}"... ${item.percent}%`;
}
