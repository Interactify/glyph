import type { ReactNode } from 'react'

export type IconName =
  | 'project' | 'session' | 'search' | 'skills' | 'variables' | 'cron' | 'settings'
  | 'play' | 'check' | 'hourglass' | 'x' | 'dot'
  | 'send' | 'stop' | 'pin' | 'edit' | 'delete' | 'copy' | 'plus' | 'export' | 'refresh' | 'branch'
  | 'menu' | 'activity' | 'folder-plus' | 'archive' | 'power'
  // tool-type icons (used per tool-call so the log shows WHAT kind of action ran)
  | 'globe' | 'terminal' | 'file' | 'code' | 'window' | 'camera' | 'list' | 'question' | 'alert' | 'history' | 'book' | 'shield'
  | 'paperclip'

const PATHS: Record<IconName, ReactNode> = {
  project: <path d="M3 6.5h6l2 2h10v10.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z" />,
  session: <path d="M4 5h16v10H9l-4 4v-4H4z" />,
  'folder-plus': (
    <>
      <path d="M3 6.5h6l2 2h10v10.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z" />
      <line x1="12" y1="11.5" x2="12" y2="17" />
      <line x1="9.25" y1="14.25" x2="14.75" y2="14.25" />
    </>
  ),
  // A box with its lid: a chat put away (Done), never the run-status ✓.
  archive: (
    <>
      <rect x="3.5" y="4.5" width="17" height="4" />
      <path d="M5 8.5v10.5a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8.5" />
      <line x1="10" y1="12.5" x2="14" y2="12.5" />
    </>
  ),
  power: (
    <>
      <line x1="12" y1="3.5" x2="12" y2="11.5" />
      <path d="M16.9 6.6a7.5 7.5 0 1 1-9.8 0" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="6.5" />
      <line x1="20" y1="20" x2="15.6" y2="15.6" />
    </>
  ),
  skills: <path d="M12 3l1.6 6.8L20.5 12l-6.9 1.6L12 20.5l-1.6-6.9L3.5 12l6.9-2.2z" />,
  variables: (
    <>
      <circle cx="8" cy="15" r="3.5" />
      <line x1="10.5" y1="12.5" x2="20" y2="3" />
      <line x1="17" y1="6" x2="19" y2="8" />
    </>
  ),
  cron: (
    <>
      <circle cx="12" cy="12" r="8" />
      <polyline points="12,7.5 12,12 15.5,14" />
    </>
  ),
  settings: (
    <>
      <line x1="4" y1="8.5" x2="20" y2="8.5" />
      <circle cx="15" cy="8.5" r="2.4" />
      <line x1="4" y1="15.5" x2="20" y2="15.5" />
      <circle cx="9" cy="15.5" r="2.4" />
    </>
  ),
  play: <polygon points="9,7 17,12 9,17" fill="currentColor" stroke="none" />,
  paperclip: <path d="M20 11.5l-8 8a5 5 0 0 1-7-7l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7L9.5 15a1.6 1.6 0 0 1-2.3-2.3l7-7" />,
  check: <polyline points="5,12.5 10,17.5 19,7" />,
  hourglass: <path d="M8 5h8M8 19h8M9 5c0 4 6 4 6 7s-6 3-6 7M15 5c0 4-6 4-6 7s6 3 6 7" />,
  x: (
    <>
      <line x1="6.5" y1="6.5" x2="17.5" y2="17.5" />
      <line x1="17.5" y1="6.5" x2="6.5" y2="17.5" />
    </>
  ),
  dot: <circle cx="12" cy="12" r="3.2" fill="currentColor" stroke="none" />,
  send: (
    <>
      <line x1="5" y1="19" x2="19" y2="6" />
      <polyline points="10,6 19,6 19,15" />
    </>
  ),
  stop: <rect x="7" y="7" width="10" height="10" rx="1.5" />,
  pin: (
    <>
      <path d="M9 3.5h6l-1 6.5 3 3.5H7l3-3.5z" />
      <line x1="12" y1="14" x2="12" y2="20.5" />
    </>
  ),
  edit: (
    <>
      <path d="M4 20l4.5-1L19 8.5l-3.5-3.5L5 15.5z" />
      <line x1="13.5" y1="6.5" x2="17.5" y2="10.5" />
    </>
  ),
  delete: (
    <>
      <polyline points="4,7 20,7" />
      <path d="M6.5 7l1 12.5h9l1-12.5" />
      <path d="M9.5 7V4h5v3" />
    </>
  ),
  copy: (
    <>
      <rect x="8" y="8" width="11" height="11" rx="2" />
      <path d="M5 15.5V5h10.5" />
    </>
  ),
  plus: (
    <>
      <line x1="12" y1="5" x2="12" y2="19" />
      <line x1="5" y1="12" x2="19" y2="12" />
    </>
  ),
  export: (
    <>
      <line x1="12" y1="4" x2="12" y2="15" />
      <polyline points="7,11 12,16 17,11" />
      <line x1="5" y1="20" x2="19" y2="20" />
    </>
  ),
  refresh: (
    <>
      <path d="M20 11a8 8 0 1 0-.6 4" />
      <polyline points="20,5 20,11 14,11" />
    </>
  ),
  branch: (
    <>
      <circle cx="7" cy="6" r="2" />
      <circle cx="7" cy="18" r="2" />
      <circle cx="17" cy="9" r="2" />
      <path d="M7 8v8M7 13c0-2 2-4 6-4" />
    </>
  ),
  globe: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <line x1="3.5" y1="12" x2="20.5" y2="12" />
      <ellipse cx="12" cy="12" rx="4" ry="8.5" />
    </>
  ),
  terminal: (
    <>
      <rect x="3" y="4.5" width="18" height="15" rx="2" />
      <polyline points="7,10 10,12.5 7,15" />
      <line x1="12.5" y1="15" x2="16.5" y2="15" />
    </>
  ),
  file: (
    <>
      <path d="M6 3.5h7l5 5v11a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4.5a1 1 0 0 1 1-1z" />
      <polyline points="13,3.5 13,9 18,9" />
    </>
  ),
  code: (
    <>
      <polyline points="9,8 5,12 9,16" />
      <polyline points="15,8 19,12 15,16" />
    </>
  ),
  window: (
    <>
      <rect x="3.5" y="5" width="17" height="14" rx="2" />
      <line x1="3.5" y1="9" x2="20.5" y2="9" />
      <circle cx="6.4" cy="7" r="0.5" fill="currentColor" stroke="none" />
      <circle cx="8.4" cy="7" r="0.5" fill="currentColor" stroke="none" />
    </>
  ),
  camera: (
    <>
      <path d="M4 8.5h3l1.5-2h7l1.5 2h3a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1z" />
      <circle cx="12" cy="13" r="3.2" />
    </>
  ),
  list: (
    <>
      <line x1="9" y1="7" x2="20" y2="7" />
      <line x1="9" y1="12" x2="20" y2="12" />
      <line x1="9" y1="17" x2="20" y2="17" />
      <circle cx="5" cy="7" r="0.7" fill="currentColor" stroke="none" />
      <circle cx="5" cy="12" r="0.7" fill="currentColor" stroke="none" />
      <circle cx="5" cy="17" r="0.7" fill="currentColor" stroke="none" />
    </>
  ),
  question: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M9.6 9.6a2.5 2.5 0 1 1 3.3 2.4c-.8.3-1.3.9-1.3 1.7v.4" />
      <circle cx="11.6" cy="16.6" r="0.6" fill="currentColor" stroke="none" />
    </>
  ),
  alert: (
    <>
      <path d="M12 4l8.5 15H3.5z" />
      <line x1="12" y1="10" x2="12" y2="14" />
      <circle cx="12" cy="16.6" r="0.6" fill="currentColor" stroke="none" />
    </>
  ),
  history: (
    <>
      <polyline points="3.5,5.5 3.5,10.5 8.5,10.5" />
      <path d="M4 10.5A8.5 8.5 0 1 1 3.8 14.5" />
      <polyline points="12,8.5 12,12.5 15,14.5" />
    </>
  ),
  book: (
    <>
      <path d="M4 5.5h6a2 2 0 0 1 2 2v12a2.2 2.2 0 0 0-2-1.4H4z" />
      <path d="M20 5.5h-6a2 2 0 0 0-2 2v12a2.2 2.2 0 0 1 2-1.4h6z" />
    </>
  ),
  shield: (
    <>
      <path d="M12 3l7 2.5v5.5c0 4.4-3 7.4-7 8.9-4-1.5-7-4.5-7-8.9V5.5z" />
      <polyline points="8.8,12 11,14.2 15.3,9.7" />
    </>
  ),
  menu: (
    <>
      <line x1="4" y1="7" x2="20" y2="7" />
      <line x1="4" y1="12" x2="20" y2="12" />
      <line x1="4" y1="17" x2="20" y2="17" />
    </>
  ),
  activity: (
    <>
      <polyline points="2.5,12 7,4 11,17 15,8 18,14 21.5,12" />
    </>
  ),
}

export function Icon({
  name,
  size = 16,
  className = '',
}: {
  name: IconName
  size?: number
  className?: string
}) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={`inline-block shrink-0 ${className}`}
      aria-hidden="true"
    >
      {PATHS[name]}
    </svg>
  )
}
