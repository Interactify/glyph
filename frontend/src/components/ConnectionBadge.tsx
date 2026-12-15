// Shows which remote employee machine the desktop app is connected to. Renders
// nothing in local mode or in a plain browser (no window.glyph).
type Conn = { mode?: string; serverUrl?: string }

export function ConnectionBadge() {
  const conn = (window as { glyph?: { connection?: Conn } }).glyph?.connection
  if (!conn || conn.mode !== 'remote') return null
  let host = conn.serverUrl || ''
  try { host = new URL(conn.serverUrl || '').host } catch { /* keep raw */ }
  return (
    <span
      title={`Connected to remote server ${conn.serverUrl}`}
      className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--border-soft)] text-[var(--muted)]"
    >
      🖥 {host}
    </span>
  )
}
