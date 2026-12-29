import { useEffect, useState, type ReactNode } from 'react'
import { useProcesses } from '../store/processes'
import { api, type ProcRecord } from '../lib/api'
import { RowMenu } from './RowMenu'
import { Button, CARD_ROW, PanelHeader, SectionHeader } from './ui'
import { useToasts } from '../store/toasts'

function LogView({ id }: { id: string }) {
  const [open, setOpen] = useState(false)
  const [log, setLog] = useState('')
  const toggle = async () => {
    if (open) { setOpen(false); return }
    const r = await api.getProcessLog(id)
    setLog(r.missing ? '(no log)' : r.log || '(empty)')
    setOpen(true)
  }
  return (
    <div className="mt-1">
      <button className="g-press text-xs text-[var(--accent)] hover:text-[var(--accent-2)]" aria-expanded={open} onClick={toggle}>
        {open ? '▲ hide log' : '▼ show log'}
      </button>
      {open && (
        <pre className="mt-1 max-h-48 overflow-auto bg-[var(--bg)] border border-[var(--border)] p-2 text-[11px] whitespace-pre-wrap">{log}</pre>
      )}
    </div>
  )
}

function ts(s: string | null) {
  return s ? s.slice(0, 19).replace('T', ' ') : ''
}

export function formatMem(bytes?: number | null): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes <= 0) return ''
  const mb = bytes / (1024 * 1024)
  if (mb < 1) return '<1 MB'
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`
  return `${Math.round(mb)} MB`
}

// Glyph owns only what Glyph started. Every row here was in fact inserted by Glyph itself
// (local Bash-tool processes, tmux/compose services from a project's dev environment, or
// Glyph's own browser Docker containers) — the Stop button still gates on `kind` rather than
// showing unconditionally, so an unrecognized kind never offers to stop something Glyph can't own.
const STOPPABLE_KINDS = new Set(['local', 'tmux', 'compose', 'container'])

// A tmux/compose row is one *service* inside a project's dev environment, but the unit
// `stop_environment` operates on is the whole tmux session — there's no per-service stop.
// `ProcessManager.stop()` also can't touch these rows at all: they were never registered in its
// in-memory process table (only `kind: 'local'` processes spawned via the agent's Bash tool are),
// so POSTing to /api/processes/{id}/stop for one is a silent no-op. So these get their own
// button that says what it actually does and calls the real devenv route for that row's project.
const ENVIRONMENT_KINDS = new Set(['tmux', 'compose'])

function Row({ p, children }: { p: ProcRecord; children?: ReactNode }) {
  const mem = p.status === 'running' ? formatMem(p.rss_bytes) : ''
  const cpu = p.status === 'running' && p.cpu_percent != null && p.cpu_percent >= 0.1
    ? `${p.cpu_percent.toFixed(1)}% CPU` : ''
  return (
    <div data-proc-row={p.id} className={`${CARD_ROW} px-3 py-2 text-[13px]`}>
      <div className="flex items-start gap-2">
        <div className="flex-1 min-w-0">
          <div className="font-mono text-[var(--accent-2)] truncate">
            {p.command}
            <span className="eyebrow ml-2">{p.kind}</span>
            {mem && <span className="sys ml-2 text-[11px] text-[var(--muted)]">{mem}</span>}
            {cpu && <span className="sys ml-1.5 text-[11px] text-[var(--faint)]">{cpu}</span>}
          </div>
          <div className="sys text-[10px] text-[var(--faint)] mt-0.5">
            {p.cwd || '—'}
            {p.pid != null && ` · pid ${p.pid}`}
            {p.started_at && ` · start ${ts(p.started_at)}`}
            {p.ended_at && ` · end ${ts(p.ended_at)}`}
            {p.status !== 'running' && ` · ${p.status}${p.exit_code != null ? ` (${p.exit_code})` : ''}`}
          </div>
        </div>
        {children}
      </div>
      <LogView id={p.id} />
    </div>
  )
}

export function ProcessPanel() {
  const { running, history } = useProcesses()
  const [busy, setBusy] = useState<string | null>(null)

  useEffect(() => { useProcesses.getState().load() }, [])

  const stop = async (id: string) => {
    setBusy(id)
    try {
      const r = await api.stopProcess(id)
      if (!r.ok) useToasts.getState().push('Could not stop the process', 'error')
      await useProcesses.getState().load()
    } finally { setBusy(null) }
  }
  // The whole tmux session is the unit `stop_environment` can act on, not one service inside it —
  // so this always stops the row's whole dev environment, and reports it exactly like the Dev env
  // tab does: a partial stop names every service that would not stop, never a generic failure.
  const stopEnvironment = async (p: ProcRecord) => {
    if (!p.project_id) { useToasts.getState().push('Could not stop — this row has no project', 'error'); return }
    setBusy(p.id)
    try {
      const r = await api.devenvStop(p.project_id)
      if (r.ok) {
        useToasts.getState().push('Dev environment stopped', 'success')
      } else if (r.failed && r.failed.length > 0) {
        const names = r.failed.map((f) => `${f.name} (${f.error})`).join('; ')
        useToasts.getState().push(`Still running — could not stop: ${names}`, 'error')
      } else {
        useToasts.getState().push(r.error || 'Could not stop the dev environment', 'error')
      }
      await useProcesses.getState().load()
    } finally { setBusy(null) }
  }
  const dismiss = async (id: string) => {
    setBusy(id)
    try { await api.deleteProcess(id); await useProcesses.getState().load() }
    finally { setBusy(null) }
  }
  const stoppable = running.filter((p) => STOPPABLE_KINDS.has(p.kind))
  const totalRss = running.reduce((acc, p) => acc + (p.rss_bytes && p.rss_bytes > 0 ? p.rss_bytes : 0), 0)
  const totalMem = formatMem(totalRss)
  const stopAll = async () => {
    setBusy('__all__')
    try {
      const envProjects = new Set<string>()
      for (const p of stoppable) {
        if (ENVIRONMENT_KINDS.has(p.kind)) {
          if (p.project_id && !envProjects.has(p.project_id)) {
            envProjects.add(p.project_id)
            await api.devenvStop(p.project_id)
          }
        } else {
          await api.stopProcess(p.id)
        }
      }
      await useProcesses.getState().load()
    } finally { setBusy(null) }
  }

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 overflow-y-auto">
      <PanelHeader title="Processes — running background processes &amp; history" />
      <div className="p-4 space-y-6">
        <section>
          <div className="mb-2 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <SectionHeader as="h2">Running now</SectionHeader>
              {totalMem && <span className="sys text-[11px] text-[var(--muted)]">{totalMem} total</span>}
            </div>
            <div className="flex items-center gap-2">
              <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void useProcesses.getState().load()}>
                Refresh
              </Button>
              {stoppable.length > 1 && (
                <Button variant="danger" size="sm" disabled={busy !== null} onClick={() => void stopAll()}>
                  {busy === '__all__' ? 'stopping…' : `Stop all (${stoppable.length})`}
                </Button>
              )}
            </div>
          </div>
          {running.length === 0 ? (
            <div className="text-[var(--faint)] text-xs">No running processes.</div>
          ) : (
            <div className="space-y-2">
              {running.map((p) => (
                <Row key={p.id} p={p}>
                  {ENVIRONMENT_KINDS.has(p.kind) ? (
                    <Button variant="danger" className="shrink-0"
                      disabled={busy === p.id} onClick={() => stopEnvironment(p)}>
                      {busy === p.id ? 'stopping…' : 'Stop environment'}
                    </Button>
                  ) : STOPPABLE_KINDS.has(p.kind) && (
                    <Button variant="danger" className="shrink-0"
                      disabled={busy === p.id} onClick={() => stop(p.id)}>
                      {busy === p.id ? 'stopping…' : p.kind === 'container' ? 'Stop container' : 'Stop'}
                    </Button>
                  )}
                </Row>
              ))}
            </div>
          )}
        </section>
        <section>
          <SectionHeader as="h2" className="mb-2">History</SectionHeader>
          {history.length === 0 ? (
            <div className="text-[var(--faint)] text-xs">No history yet.</div>
          ) : (
            <div className="space-y-2">
              {history.map((p) => (
                <Row key={p.id} p={p}>
                  {/* Removing a finished row is housekeeping: its menu (redesign A2 Task 5). */}
                  {busy !== p.id && (
                    <RowMenu label="Process actions" actions={[
                      { key: 'remove', label: 'Remove from history', icon: 'delete', onSelect: () => { void dismiss(p.id) } },
                    ]} />
                  )}
                </Row>
              ))}
            </div>
          )}
        </section>
      </div>
    </main>
  )
}
