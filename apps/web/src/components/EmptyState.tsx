/** Centered empty-state placeholder used by screens with no data yet. */
import type {ReactNode} from 'react';
import {Icon, type IconName} from './Icon';
import styles from './EmptyState.module.css';

interface EmptyStateProps {
  icon: IconName;
  title: string;
  description: string;
  action?: ReactNode;
  /** Highlight the icon tile, e.g. while a file is dragged over the zone. */
  active?: boolean;
}

export function EmptyState({
  icon,
  title,
  description,
  action,
  active = false,
}: EmptyStateProps) {
  return (
    <div className={styles.empty}>
      <div className={`${styles.icon} ${active ? styles.iconActive : ''}`}>
        <Icon name={icon} size={26} />
      </div>
      <h2 className={styles.title}>{title}</h2>
      <p className={styles.description}>{description}</p>
      {action && <div className={styles.actions}>{action}</div>}
    </div>
  );
}
