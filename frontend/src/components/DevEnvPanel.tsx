import { useEffect, useState } from 'react'
import { Button, CARD, CARD_ROW } from './ui'
import { Icon } from './Icon'
import { EmptyState } from './EmptyState'
import { useDevEnv } from '../store/devenv'
import { useProjects } from '../store/projects'
import { serviceLabel, attachHint, readmeHeadline, type DevReadme, type DevService } from '../lib/devenvView'
import { api } from '../lib/api'
import { useToasts } from '../store/toasts'

function OutputToggle({ projectId, name }: { projectId: string; name: string }) {
  const [open, setOpen] = useState(false)
  const [output, setOutput] = useState('')
  const toggle = async () => {
    if (open) { setOpen(false); return }
    const r = await api.devenvOutput(projectId, name)
    setOutput(r.error ? `(${r.error})` : (r.output || '(empty)'))
    setOpen(true)
  }
  return (
    <div className="mt-1">
      <button className="g-press text-xs text-[var(--accent)] hover:text-[var(--accent-2)]" aria-expanded={open} onClick={toggle}>
        {open ? '▲ hide output' : '▼ show output'}
      </button>
      {open && (
        <pre className="mt-1 max-h-48 overflow-auto bg-[var(--bg)] border border-[var(--border)] p-2 text-[11px] whitespace-pre-wrap">{output}</pre>
      )}
    </div>
  )
}

function ServiceRow({ projectId, s }: { projectId: string; s: DevService }) {
  return (
    <div className={`${CARD_ROW} px-3 py-2 text-[13px]`}>
      <div className="flex items-start gap-2">
        <div className="flex-1 min-w-0">
          <div className="text-[var(--accent-2)] truncate">{s.name}</div>
          <div className="sys text-[10px] text-[var(--faint)] mt-0.5">
            {serviceLabel(s)}
            {s.state && ` · ${s.state}`}
            {s.reason && ` · ${s.reason}`}
          </div>
          <div className="sys text-[10px] text-[var(--faint)] mt-0.5 truncate">{s.start}</div>
        </div>
      </div>
      <OutputToggle projectId={projectId} name={s.name} />
    </div>
  )
}

// Per-project tab: what Glyph would start for this repo's dev environment (docker-compose,
// Procfile, package.json scripts, Makefile targets — or a declared override), and whether it's
// running right now. The rich view lives in the terminal (see attachHint) — this is status +
// control only, never a rendered tmux pane.
export function DevEnvPanel({ projectId }: { projectId: string | null }) {
  const services = useDevEnv((s) => s.services)
  const error = useDevEnv((s) => s.error)
  // `preview` (the LAN link) lives in the store, not here: this panel unmounts on every tab
  // switch, and a component-local `useState` would drop the link the user asked to be able to
  // come back to. The store keeps it for the session and clears it itself on a project change.
  const preview = useDevEnv((s) => s.preview)
  const [readme, setReadme] = useState<DevReadme | null>(null)

  useEffect(() => {
    if (projectId) useDevEnv.getState().load(projectId)
    setReadme(null)
  }, [projectId])

  const handleStart = async () => {
    if (!projectId) return
    setReadme(null)
    const r = await useDevEnv.getState().start(projectId)
    if (r.alreadyRunning) useToasts.getState().push(r.message || 'Already running', 'info')
    else if (r.ok) useToasts.getState().push('Dev environment started', 'success')
    else useToasts.getState().push(r.error || 'Not every service became ready — see reasons below', 'error')
    // Check the repo's own instructions against what ACTUALLY ran — this start's own result, not a
    // hand-written list. Nothing came up (or nothing was started) means nothing to document.
    if (!r.alreadyRunning && r.services && r.services.length > 0) {
      setReadme(await api.devenvReadme(projectId, r.services))
    }
    // The dev server printed its own URL and nothing had one yet. Say so here — the canonical field
    // is on the Project → Overview tab, and a write the user never sees is indistinguishable from a
    // guess. Reloading the projects makes that field show what was observed rather than staying blank.
    if (r.preview?.written && r.preview.url) {
      useToasts.getState().push(`Preview URL set from the dev server: ${r.preview.url}`, 'success')
      await useProjects.getState().load()
    }
  }

  const handleStop = async () => {
    if (!projectId) return
    const r = await useDevEnv.getState().stop(projectId)
    if (r.ok) {
      useToasts.getState().push('Dev environment stopped', 'success')
      // A stop that worked can still leave the port spoken for. Saying so here is the only warning
      // the person gets before the next Start refuses that service for the same reason.
      for (const w of r.warnings || []) useToasts.getState().push(w.warning, 'error')
    } else if (r.failed && r.failed.length > 0) {
      // A service that would not stop is still running — say exactly which ones, never a generic toast.
      const names = r.failed.map((f) => `${f.name} (${f.error})`).join('; ')
      useToasts.getState().push(`Still running — could not stop: ${names}`, 'error')
    } else {
      useToasts.getState().push(r.error || 'Could not stop the dev environment', 'error')
    }
  }

  const copyAttach = () => {
    if (!projectId) return
    navigator.clipboard?.writeText(attachHint(projectId))
    useToasts.getState().push('Attach command copied', 'success')
  }

  if (!projectId) return <EmptyState title="No project selected" />

  return (
    <div className="p-4 space-y-4 overflow-y-auto">
      <div className="flex items-center gap-2">
        <Button onClick={handleStart}><Icon name="play" size={12} /> Start</Button>
        <Button variant="danger" onClick={handleStop}><Icon name="stop" size={12} /> Stop</Button>
      </div>

      {error && (
        <div className="g-fail text-xs px-3 py-2 border border-[var(--danger-border)] bg-[var(--danger-bg)] text-[var(--danger)]">
          {error}
        </div>
      )}

      {readme && (
        <div className={`${CARD} text-xs px-3 py-2 space-y-1`}>
          <div className="text-[var(--text)]">{readmeHeadline(readme)}</div>
          {readme.why && <div className="text-[10px] text-[var(--faint)] whitespace-pre-wrap">{readme.why}</div>}
        </div>
      )}

      {preview?.url && (
        <div className={`${CARD} text-xs px-3 py-2 space-y-1`}>
          {preview.lan_url ? (
            <>
              <div className="text-[var(--text)]">
                Open it:{' '}
                <a href={preview.lan_url} target="_blank" rel="noreferrer"
                   className="underline text-[var(--accent,var(--text))]">{preview.lan_url}</a>
              </div>
              <div className="text-[10px] text-[var(--faint)]">
                The dev server printed this address itself, so it is listening beyond localhost.
              </div>
            </>
          ) : (
            <>
              <div className="text-[var(--text)]">
                Open it:{' '}
                <a href={preview.url} target="_blank" rel="noreferrer"
                   className="underline text-[var(--accent,var(--text))]">{preview.url}</a>
              </div>
              <div className="text-[10px] text-[var(--faint)]">
                The server printed no network address, so this only opens on the machine running
                Glyph. Start it with <code>--host</code> to reach it from another machine.
              </div>
            </>
          )}
        </div>
      )}

      {services.length === 0 ? (
        <EmptyState title="No dev-environment services detected"
          hint="Glyph looks for a compose file (compose.yaml, docker-compose.yaml or docker-compose.yml), a Procfile, package.json scripts and Makefile dev/up/start targets in this project's root — or a `.glyph/dev-env.yaml` override." />
      ) : (
        <div className="space-y-2">
          {services.map((s) => <ServiceRow key={s.name} projectId={projectId} s={s} />)}
        </div>
      )}

      <div className="flex items-center gap-2 text-xs text-[var(--faint)]">
        <span>Attach in your terminal:</span>
        <code className="px-1.5 py-0.5 bg-[var(--panel)] border border-[var(--border)] text-[var(--text)]">
          {attachHint(projectId)}
        </code>
        <Button variant="ghost" onClick={copyAttach}>copy</Button>
      </div>
    </div>
  )
}
