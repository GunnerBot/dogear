/**
 * Lean toast notifications: a React context plus CSS transitions, no library.
 *
 * `ToastProvider` wraps the app and renders a fixed, stacked notification
 * region; anything inside calls `useToast()` to push one. Toasts auto-dismiss,
 * can be closed by hand, stack newest-last, and announce themselves to assistive
 * tech (success = polite `status`, error = assertive `alert`). Motion is CSS
 * only, so `prefers-reduced-motion` is honored by the global media block.
 */
import {useCallback, useRef, useState, type ReactNode} from 'react';
import {Icon} from './Icon';
import {ToastContext, type ShowToast} from './toast-context';
import styles from './Toast.module.css';

interface ToastItem {
  id: number;
  variant: 'success' | 'error';
  title: string;
  /** True once dismissal starts, so the card can play its exit before removal. */
  leaving: boolean;
}

/** How long a toast lingers before auto-dismiss. Mirrors the timer bar in CSS. */
const AUTO_DISMISS_MS = 5000;
/** Exit-animation window before the card is removed from the DOM. */
const EXIT_MS = 220;

export function ToastProvider({children}: {children: ReactNode}) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextId = useRef(0);

  const remove = useCallback((id: number) => {
    setToasts((prev) => prev.filter((toast) => toast.id !== id));
  }, []);

  const dismiss = useCallback(
    (id: number) => {
      setToasts((prev) =>
        prev.map((toast) =>
          toast.id === id ? {...toast, leaving: true} : toast,
        ),
      );
      window.setTimeout(() => remove(id), EXIT_MS);
    },
    [remove],
  );

  const show = useCallback<ShowToast>(
    (options) => {
      const id = nextId.current++;
      setToasts((prev) => [...prev, {...options, id, leaving: false}]);
      window.setTimeout(() => dismiss(id), AUTO_DISMISS_MS);
    },
    [dismiss],
  );

  return (
    <ToastContext.Provider value={show}>
      {children}
      <div className={styles.region} aria-label="Notifications">
        {toasts.map((toast) => (
          <ToastCard key={toast.id} toast={toast} onDismiss={dismiss} />
        ))}
      </div>
    </ToastContext.Provider>
  );
}

function ToastCard({
  toast,
  onDismiss,
}: {
  toast: ToastItem;
  onDismiss: (id: number) => void;
}) {
  const {id, variant, title, leaving} = toast;
  const isError = variant === 'error';
  const className = [
    styles.toast,
    styles[variant],
    leaving ? styles.leaving : '',
  ].join(' ');
  return (
    <div className={className} role={isError ? 'alert' : 'status'}>
      <span className={styles.iconTile} aria-hidden="true">
        <Icon name={isError ? 'alert' : 'check'} size={16} />
      </span>
      <p className={styles.title}>{title}</p>
      <button
        type="button"
        className={styles.close}
        aria-label="Dismiss notification"
        onClick={() => onDismiss(id)}
      >
        <Icon name="close" size={14} />
      </button>
      <span className={styles.timer} aria-hidden="true" />
    </div>
  );
}
