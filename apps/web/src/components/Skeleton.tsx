/**
 * Shimmer placeholders shown while a list loads, so the layout settles before
 * data arrives instead of flashing a "Loading..." line. Presentation only -
 * each variant mirrors the real content it stands in for. The container
 * announces itself as busy for assistive tech; the bars are decorative.
 */
import styles from './Skeleton.module.css';

/** A single shimmering bar. */
function Bar({
  width,
  height = 12,
  className,
}: {
  width: number | string;
  height?: number;
  className?: string;
}) {
  const w = typeof width === 'number' ? `${width}px` : width;
  return (
    <span
      className={`${styles.bar} ${className ?? ''}`}
      style={{width: w, height}}
    />
  );
}

/** Library table rows. */
export function LibrarySkeleton() {
  return (
    <div className={styles.rows} role="status" aria-label="Loading your library">
      {Array.from({length: 6}, (_, i) => (
        <div className={styles.row} key={i}>
          <Bar width={16} height={16} className={styles.square} />
          <Bar width={18} height={18} className={styles.square} />
          <Bar width={`${52 - i * 4}%`} className={styles.grow} />
          <Bar width={40} />
          <Bar width={72} />
          <Bar width={62} height={18} className={styles.pill} />
        </div>
      ))}
    </div>
  );
}

/** Sessions sidebar entries. */
export function SessionsSkeleton() {
  return (
    <div className={styles.sessions} role="status" aria-label="Loading chats">
      {Array.from({length: 5}, (_, i) => (
        <div className={styles.session} key={i}>
          <Bar width={`${78 - i * 6}%`} height={13} />
          <Bar width={54} height={10} />
        </div>
      ))}
    </div>
  );
}

/** Document picker rows. */
export function DocumentsSkeleton() {
  return (
    <div className={styles.cards} role="status" aria-label="Loading your documents">
      {Array.from({length: 4}, (_, i) => (
        <div className={styles.card} key={i}>
          <Bar width={18} height={18} className={styles.square} />
          <Bar width={18} height={18} className={styles.square} />
          <Bar width={`${58 - i * 6}%`} className={styles.grow} />
          <Bar width={48} height={10} />
        </div>
      ))}
    </div>
  );
}
