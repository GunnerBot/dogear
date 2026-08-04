/** Left icon rail: product mark plus primary navigation. */
import {NavLink} from 'react-router-dom';
import {Icon, type IconName} from './Icon';
import styles from './NavRail.module.css';

interface NavItem {
  to: string;
  label: string;
  icon: IconName;
}

const NAV_ITEMS: NavItem[] = [
  {to: '/', label: 'Chat', icon: 'chat'},
  {to: '/documents', label: 'Library', icon: 'library'},
];

export function NavRail() {
  return (
    <nav className={styles.rail} aria-label="Primary">
      <div className={styles.logo} title="dogear">
        <Icon name="logo" size={24} />
      </div>
      <ul className={styles.items}>
        {NAV_ITEMS.map((item) => (
          <li key={item.to}>
            <NavLink
              to={item.to}
              end={item.to === '/'}
              className={({isActive}) =>
                isActive ? `${styles.link} ${styles.active}` : styles.link
              }
              title={item.label}
              aria-label={item.label}
            >
              <Icon name={item.icon} size={22} />
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}
