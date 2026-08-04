/** Top-level app frame: fixed left nav rail beside the routed content area. */
import {Outlet} from 'react-router-dom';
import {NavRail} from '../components/NavRail';
import styles from './AppShell.module.css';

export function AppShell() {
  return (
    <div className={styles.shell}>
      <NavRail />
      <div className={styles.main}>
        <Outlet />
      </div>
    </div>
  );
}
