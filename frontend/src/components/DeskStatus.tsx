import { useEffect, useState } from 'react'
import { api, type DeskApp, type DeskIssue, type DeskMode, type DeskRepoView, type DeskSetup, type DeskView } from '../lib/api'
import { QUEUED_GLYPH, STATUS_GLYPH, WAITING_GLYPH } from '../lib/status'
import { StatusGlyph } from './StatusGlyph'

// What the issue desk saw and does for one project (docs/superpowers/specs/2026-11-30-desk-status-
// design.md): per repository when it last read GitHub — or the error, never a check mark over a
// failure — and each issue it holds, what it skipped and why. On 30/11 a skipped issue said nothing
// anywhere; this is where it says it. So is the environment's trouble — containers that were not
// running, an app that would not start, why a run stopped — which the issue on GitHub never carries.
// Nothing at all when no repository of the project is on the desk.

const POLL_MS = 20_000

// The states the desk works in (a model run is going) — the rest wait on GitHub, a person or a turn.
export const BUSY = new Set(['investigating', 'fixing', 'testing', 'merging', 'deploying', 'beta-testing'])
// Glyph's turn next (queued for a run) — the rest of the non-busy states wait on a person or GitHub.
const QUEUED = new Set(['queued', 'queued-fix', 'deploy-wait', 'revert-wait'])

export function markOf(state: string) {
  if (BUSY.has(state)) return STATUS_GLYPH.running
  if (state === 'shipped') return STATUS_GLYPH.done
  if (state === 'stopped') return STATUS_GLYPH.stopped
  return QUEUED.has(state) ? QUEUED_GLYPH : WAITING_GLYPH
}

const WORDS: Record<string, string> = {
  queued: 'queued — investigated next',
  investigating: 'investigating',
  question: 'asked a question — waits for a reply',
  stopped: 'stopped',
  'needs-human': 'needs a person — remove the glyph:needs-human label and comment to let Glyph go on',
  'queued-fix': 'fix queued',
  'no-change': 'nothing should change — comment on GitHub to send it back',
  proposed: 'a fix is ready — a person merges it',
  fixing: 'fixing',
  testing: 'testing the fix',
  merging: 'merging',
  'deploy-wait': 'merged — waits for the beta deploy',
  deploying: 'deploying to beta',
  'beta-testing': 'testing on beta',
  'revert-wait': 'failed on beta — waits to be reverted',
  shipped: 'merged',
}

/** A desk state in words. On Fix issues and Autopilot nothing waits for a go: an answer goes straight on to the fix. */
export function stateWords(state: string, mode: DeskMode): string {
  if (state === 'answered') {
    return mode === 'fix' ? 'answered — the fix is next' : 'answered — reply on GitHub to continue'
  }
  return WORDS[state] ?? state
}

const MODE_WORDS: Record<DeskMode, string> = { off: 'Off', investigate: 'Investigate', fix: 'Fix issues' }

export function clock(seconds: number): string {
  const d = new Date(seconds * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

export function since(seconds: number | null): string {
  if (!seconds) return ''
  const s = Math.max(0, Date.now() / 1000 - seconds)
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min`
  if (s < 48 * 3600) return `${Math.round(s / 3600)} h`
  return `${Math.round(s / 86400)} days`
}

export function DeskStatus({ projectId, onOpenSession, onOpenDesk, onView, issues = true, className = '' }: {
  projectId: string; onOpenSession?: (projectId: string, sessionId: string) => void
  /** Where the desk's own tab is, when this is shown somewhere else (Overview). */
  onOpenDesk?: () => void
  /** Each answer, for what is shown beside this. */
  onView?: (view: DeskView) => void
  /** False where the issues have a list of their own (the desk's tab). */
  issues?: boolean
  className?: string
}) {
  const [view, setView] = useState<DeskView | null>(null)
  // The last answer stays on screen when Glyph stops answering — said so, never passed off as live.
  const [unreachable, setUnreachable] = useState(false)
  useEffect(() => {
    let live = true
    setView(null)                       // another project's desk is never shown under this one
    setUnreachable(false)
    const load = () => {
      Promise.resolve().then(() => api.getDesk(projectId))
        .then((v) => { if (live && v?.ok) { setView(v); onView?.(v); setUnreachable(false) } })
        .catch(() => { if (live) setUnreachable(true) })
    }
    load()
    const id = setInterval(load, POLL_MS)
    return () => { live = false; clearInterval(id) }
  }, [projectId, onView])
  if (!view || view.repos.length === 0) return null
  const minutes = Math.max(1, Math.round(view.poll_seconds / 60))
  return (
    <div className={`space-y-2 text-xs ${className}`} data-desk-status="">
      {onOpenDesk && (
        <button type="button" className="sys text-[11px] text-[var(--accent)] hover:underline" onClick={onOpenDesk}>
          Open the issue desk →
        </button>
      )}
      {unreachable && <div className="text-[var(--warn)]">Glyph did not answer — this may be out of date.</div>}
      {view.error && (
        <div className="text-[var(--warn)]">The issue desk failed at {clock(view.error.at)}: {view.error.error}</div>
      )}
      {view.repos.map((r) => (
        <DeskRepo key={r.slug} r={r} minutes={minutes} pollSeconds={view.poll_seconds} projectId={projectId} issues={issues}
                  startContainers={!!view.start_containers} onOpenSession={onOpenSession} />
      ))}
    </div>
  )
}

function DeskRepo({ r, minutes, pollSeconds, projectId, startContainers, issues, onOpenSession }: {
  r: DeskRepoView; minutes: number; pollSeconds: number; projectId: string; startContainers: boolean; issues: boolean
  onOpenSession?: (projectId: string, sessionId: string) => void
}) {
  const name = r.slug.split('__').slice(1).join('__') || r.slug
  // A pass older than a few polls means the desk stopped reading GitHub: say when, as a warning.
  const late = r.checked_at != null && Date.now() / 1000 - r.checked_at > Math.max(3 * pollSeconds, 900)
  const read = r.checked_at == null ? <span className="text-[var(--faint)]">not checked yet</span>
    : !r.ok ? <span className="text-[var(--warn)]">GitHub read failed at {clock(r.checked_at)}: {r.error}</span>
      : late ? <span className="text-[var(--warn)]">last checked {new Date(r.checked_at * 1000).toLocaleString()} — not since</span>
        : <span className="text-[var(--faint)]">checked {clock(r.checked_at)}</span>
  const [released, setReleased] = useState(false)
  const [failed, setFailed] = useState('')
  useEffect(() => { if (!r.braked) setReleased(false) }, [r.braked])     // it may stop again later
  // Choosing the same setting again is what releases the brake (db.set_desk).
  const goOn = async () => {
    setFailed('')
    try {
      const res = await api.setDesk(r.slug, { mode: r.mode === 'fix' && r.hunt ? 'autopilot' : r.mode,
        scope: r.scope, branch: r.branch, project_id: projectId })
      if (res.ok) setReleased(true)
      else setFailed(res.error || 'Glyph refused')
    } catch { setFailed('Glyph did not answer') }
  }
  // "Nothing for Glyph" only after a read that worked — never over a failure or before the first one.
  const quiet = r.ok === true && r.issues.length === 0 && r.skipped.length === 0
  return (
    <div className="space-y-0.5">
      <div className="sys text-[11px] text-[var(--muted)]">
        Issue desk · {name} · {r.mode === 'fix' && r.hunt ? 'Autopilot' : MODE_WORDS[r.mode] ?? r.mode} → {r.branch || '-'} · {read}
      </div>
      {!!r.braked && !released && (
        <div className="flex items-center gap-2 text-[var(--warn)]" data-desk-brake="">
          <span>{r.braked} fixes in a row did not pass, so Glyph starts no new ones here.{failed && ` ${failed}.`}</span>
          <button type="button" className="ml-auto shrink-0 text-[var(--accent)] hover:underline"
                  onClick={goOn}>Let Glyph go on</button>
        </div>
      )}
      {r.setup && <SetupLine slug={r.slug} setup={r.setup} projectId={projectId} onOpenSession={onOpenSession} />}
      {issues && r.issues.map((i) => (
        <IssueLine key={i.number} i={i} mode={r.mode} setup={r.setup?.state} projectId={projectId} onOpenSession={onOpenSession} />
      ))}
      {r.skipped.map((s) => (
        <div key={`skip-${s.number}`} className="g-row flex items-center gap-2 text-[var(--faint)]">
          <span className="truncate">#{s.number} {s.title}</span>
          <span className="ml-auto shrink-0">skipped: {s.reason}</span>
          <a href={s.url} target="_blank" rel="noreferrer" aria-label={`Open #${s.number} on GitHub`}
             className="shrink-0 hover:text-[var(--accent)]">GitHub ↗</a>
        </div>
      ))}
      {r.scope === 'new' && r.seen > 0 && (
        <div className="text-[var(--faint)]">{r.seen} older issue{r.seen === 1 ? '' : 's'} left alone (New from now on)</div>
      )}
      {quiet && <div className="text-[var(--faint)]">No open issues for Glyph — it looks again every {minutes} min.</div>}
      {r.app && <AppLine app={r.app} startContainers={startContainers} />}
    </div>
  )
}

// How Glyph set the repository up: what its own files asked for, and that the tests ran — or what is
// missing, which its fixes and bug hunts wait for.
function SetupLine({ slug, setup, projectId, onOpenSession }: {
  slug: string; setup: DeskSetup; projectId: string; onOpenSession?: (projectId: string, sessionId: string) => void
}) {
  const [asked, setAsked] = useState(false)
  const [failed, setFailed] = useState('')
  useEffect(() => { if (setup.state !== 'missing') setAsked(false) }, [setup.state])     // it may fail again later
  const again = async () => {
    setFailed('')
    try {
      const res = await api.retrySetup(slug)
      if (res.ok) setAsked(true)
      else setFailed(res.error || 'Glyph refused')
    } catch { setFailed('Glyph did not answer') }
  }
  const open = setup.session_id && onOpenSession && (
    <button type="button" className="shrink-0 hover:text-[var(--accent)]"
            onClick={() => onOpenSession(projectId, setup.session_id)}>Open setup run</button>
  )
  if (setup.state === 'missing') {
    return (
      <div className="flex items-center gap-2 text-[var(--warn)]" data-desk-setup="missing">
        <span className="truncate" title={setup.why}>
          Setup missing: {setup.why.split('\n')[0]}. Fixes and bug hunts wait.{failed && ` ${failed}.`}
        </span>
        <span className="ml-auto flex shrink-0 gap-2">
          {open}
          {asked ? <span>Trying again</span>
            : <button type="button" className="text-[var(--accent)] hover:underline" onClick={again}>Try again</button>}
        </span>
      </div>
    )
  }
  if (setup.state === 'running') {
    return <div className="flex items-center gap-2 text-[var(--muted)]" data-desk-setup="running"><span>{setup.why}{setup.at ? ` · ${since(setup.at)}` : ''}</span>{open}</div>
  }
  const from = setup.versions.map((v) => `${v.what} (${v.file})`).join(', ')
  const ran = setup.no_tests ? 'no tests to prove it with'
    : setup.passed + setup.failed === 0 ? `${(setup.checks ?? []).join(', ') || 'its tests'} passed`
    : `${(setup.passed + setup.failed).toLocaleString('en-US')} tests ran${setup.failed ? `, ${setup.failed} fail on this branch` : ''}`
  return (
    <div className="flex items-center gap-2 text-[var(--faint)]" data-desk-setup="ready">
      <span className="truncate" title={setup.why || undefined}>
        Setup ready{from && ` · ${from}`} · {ran}{setup.at ? ` · ${new Date(setup.at * 1000).toLocaleDateString()} ${clock(setup.at)}` : ''}
      </span>
      {open}
    </div>
  )
}

// How the app came up for the last run — only when it was not usable: a run that had its app needs no line.
function AppLine({ app, startContainers }: { app: DeskApp; startContainers: boolean }) {
  const down = (app.containers_down ?? []).map((n) => n.split('/').slice(1).join('/') || n)
  if (app.url && down.length === 0) return null
  return (
    <div className="space-y-0.5 text-[var(--warn)]" data-desk-app="">
      {down.length > 0 && (
        <div>
          Containers not running in the last run: {down.join(', ')}
          {startContainers ? ' — Glyph tried to start them' : ' — allow the desk to start them in the Issue desk tab'}
        </div>
      )}
      {!app.url && app.why && (
        <div className="truncate" title={app.why}>The last run had no app to use ({clock(app.at)}): {app.why}</div>
      )}
    </div>
  )
}

// What stands still until the repository is set up: everything while the setup runs, only the fixes
// when something is missing (an investigation goes on without).
export function waitsForSetup(state: string, setup?: DeskSetup['state']): boolean {
  return (state === 'queued-fix' && (setup === 'running' || setup === 'missing')) || (state === 'queued' && setup === 'running')
}

function IssueLine({ i, mode, setup, projectId, onOpenSession }: {
  i: DeskIssue; mode: DeskMode; setup?: DeskSetup['state']; projectId: string
  onOpenSession?: (projectId: string, sessionId: string) => void
}) {
  const busy = BUSY.has(i.state)
  const label = `#${i.number} ${i.title}`.trim()
  const why = i.state === 'stopped' ? i.stopped_why || i.reason : i.stopped_why
  const words = (waitsForSetup(i.state, setup) ? `${i.state === 'queued' ? 'queued' : 'fix queued'} — waits for the setup`
    : stateWords(i.state, mode)) + (why ? `: ${why}` : '')
    + (i.pr_number ? ` · PR #${i.pr_number}` : '') + (busy && i.since ? ` · ${since(i.since)}` : '')
  return (
    <div className="g-row flex items-center gap-2">
      <StatusGlyph mark={markOf(i.state)} title={i.state} />
      {i.session_id && onOpenSession ? (
        <button type="button" className="truncate text-left text-[var(--text)] hover:text-[var(--accent)]"
                title="Open the session" onClick={() => onOpenSession(projectId, i.session_id)}>{label}</button>
      ) : <span className="truncate text-[var(--text)]">{label}</span>}
      <span className={`ml-auto shrink-0 ${busy ? 'text-[var(--accent)]' : 'text-[var(--muted)]'}`}>{words}</span>
      <a href={i.url} target="_blank" rel="noreferrer" aria-label={`Open #${i.number} on GitHub`}
         className="shrink-0 text-[var(--faint)] hover:text-[var(--accent)]">GitHub ↗</a>
    </div>
  )
}
