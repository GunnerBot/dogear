/**
 * Minimal inline SVG icon set. Stroke-based, inherits `currentColor`, sized via
 * the `size` prop. Kept in-repo rather than pulling an icon dependency for the
 * handful of glyphs the shell needs.
 */
import type {SVGProps} from 'react';

export type IconName =
  | 'chat'
  | 'library'
  | 'upload'
  | 'file'
  | 'close'
  | 'send'
  | 'sources'
  | 'logo'
  | 'search'
  | 'grid'
  | 'list'
  | 'check'
  | 'alert'
  | 'trash'
  | 'outline'
  | 'chevron';

interface IconProps extends SVGProps<SVGSVGElement> {
  name: IconName;
  size?: number;
}

const PATHS: Record<IconName, React.ReactNode> = {
  chat: <path d="M4 5h16v11H8l-4 4V5z" />,
  library: (
    <>
      <path d="M4 5h5v14H4z" />
      <path d="M10 5h4v14h-4z" />
      <path d="M16 6l4 1-3 13-4-1" />
    </>
  ),
  upload: (
    <>
      <path d="M12 16V4" />
      <path d="M7 9l5-5 5 5" />
      <path d="M4 20h16" />
    </>
  ),
  file: (
    <>
      <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" />
      <path d="M14 3v5h5" />
    </>
  ),
  close: (
    <>
      <path d="M6 6l12 12" />
      <path d="M18 6L6 18" />
    </>
  ),
  send: (
    <>
      <path d="M5 12h13" />
      <path d="M12 5l7 7-7 7" />
    </>
  ),
  sources: (
    <>
      <path d="M4 6h11" />
      <path d="M4 12h16" />
      <path d="M4 18h9" />
    </>
  ),
  logo: (
    <>
      <path d="M6 4h8l4 4v12H6z" />
      <path d="M9 12h6" />
      <path d="M9 16h4" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-4-4" />
    </>
  ),
  grid: (
    <>
      <rect x="4" y="4" width="6" height="6" />
      <rect x="14" y="4" width="6" height="6" />
      <rect x="4" y="14" width="6" height="6" />
      <rect x="14" y="14" width="6" height="6" />
    </>
  ),
  list: (
    <>
      <path d="M8 6h12" />
      <path d="M8 12h12" />
      <path d="M8 18h12" />
      <path d="M4 6h.01" />
      <path d="M4 12h.01" />
      <path d="M4 18h.01" />
    </>
  ),
  check: <path d="M5 13l4 4L19 7" />,
  trash: (
    <>
      <path d="M4 7h16" />
      <path d="M10 4h4" />
      <path d="M6 7l1 13h10l1-13" />
      <path d="M10 11v6" />
      <path d="M14 11v6" />
    </>
  ),
  alert: (
    <>
      <path d="M12 4l9 16H3z" />
      <path d="M12 10v4" />
      <path d="M12 17h.01" />
    </>
  ),
  outline: (
    <>
      <path d="M8 6h12" />
      <path d="M11 12h9" />
      <path d="M11 18h9" />
      <path d="M4 6h.01" />
      <path d="M7 12h.01" />
      <path d="M7 18h.01" />
    </>
  ),
  chevron: <path d="M9 6l6 6-6 6" />,
};

export function Icon({name, size = 20, ...rest}: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...rest}
    >
      {PATHS[name]}
    </svg>
  );
}
