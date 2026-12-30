import { useEffect, useState } from 'react'
import { Button, Input, Pill, Select } from './ui'
import { api, type DeskChoice, type DeskHunt, type DeskHuntStatus, type DeskSetting, type Part } from '../lib/api'
import { useRepos } from '../store/repos'
import { useParts } from '../store/parts'
import { useProjects } from '../store/projects'
import { useChatModels } from '../lib/sessionModel'
import { useToasts } from '../store/toasts'

// The "Works on" choice that opens the new-branch field. Never a branch: git allows the name, but the
// server refuses to create one starting with +.
const CREATE = '+create'

// The issue desk on one part (docs/superpowers/specs/2026-11-28-issue-desk-investigate-design.md and
// …-fix-deploy-hunt-design.md): Off, Investigate, Fix issues or Autopilot (Fix issues + Glyph's own bug hunt), all open issues or only new ones, and
// the branch Glyph works on. On the repository's default branch, Fix means PRs only — a person merges. One value per
// REPOSITORY underneath — a part is a repository — so a repository turned on in another project
// shows here as that, and is changed there.
export function PartDesk({ projectId, part }: { projectId: string; part: Part }) {
  const repo = useRepos((s) => (s.repos ?? []).find((r) => r.slug === part.repo_slug))
  const projects = useProjects((s) => s.projects)
  const [branches, setBranches] = useState<string[] | null>(null)
  const [branch, setBranch] = useState('')
  const [note, setNote] = useState('')
  const [newBranch, setNewBranch] = useState<string | null>(null)    // null = the field is closed
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState('')
  const [hunt, setHunt] = useState<DeskHunt | null>(null)
  const [huntStatus, setHuntStatus] = useState<DeskHuntStatus | null>(null)
  const [triggeringHunt, setTriggeringHunt] = useState(false)

  useEffect(() => {
    if (!repo) return
    setBranch(repo.desk_branch || '')
    void (async () => {
      const r = await api.getBranches(repo.slug)
      if (!r?.ok) {
        // An empty picker hid a dead credential once (29/11): say what GitHub answered instead.
        const err = r?.error || 'no answer'
        setNote(/401|Bad credentials/.test(err) ? "GitHub refused Glyph's access — reconnect in Repos"
          : `Could not read branches: ${err}`)
        return
      }
      setBranches(r.branches ?? [])
      if (!repo.desk_branch && r.suggested) setBranch(r.suggested)
    })()
  }, [repo?.slug]) // eslint-disable-line react-hooks/exhaustive-deps

  // Glyph's own hunt for bugs: last result plus live hunt status, refreshed while Autopilot is on.
  useEffect(() => {
    if (!repo || repo.desk_mode !== 'fix' || !repo.desk_hunt) {
      setHunt(null)
      setHuntStatus(null)
      return
    }
    let live = true
    const load = () => {
      void Promise.resolve().then(() => api.getHunts(repo.slug)).then((r) => {
        if (!live || !r) return
        setHunt((r.hunts ?? []).find((h) => h.part === part.name) ?? null)
        setHuntStatus(r.status ?? null)
      }).catch(() => {})
    }
    load()
    const id = setInterval(load, 20_000)
    return () => { live = false; clearInterval(id) }
  }, [repo?.slug, repo?.desk_mode, repo?.desk_hunt, part.name]) // eslint-disable-line react-hooks/exhaustive-deps

  const elsewhere = repo && repo.desk_mode && repo.desk_mode !== 'off' && repo.desk_project_id
    && repo.desk_project_id !== projectId
  if (elsewhere) {
    const where = projects.find((p) => p.id === repo.desk_project_id)?.name ?? repo.desk_project_id
    const what = repo.desk_mode === 'fix' ? (repo.desk_hunt ? 'Autopilot' : 'Fix issues') : 'Investigate'
    return <div className="text-[11px] text-[var(--muted)]">{what} (set in {where})</div>
  }

  // What the person picked: Autopilot is Fix issues that also finds its own bugs (desk_hunt).
  const mode: DeskChoice = repo?.desk_mode === 'fix' && repo.desk_hunt ? 'autopilot' : repo?.desk_mode ?? 'off'
  const scope = repo?.desk_scope ?? 'all'

  async function save(next: Partial<DeskSetting>) {
    if (!repo) return
    const body: DeskSetting = { mode, scope, branch, project_id: projectId, ...next }
    const res = await api.setDesk(repo.slug, body)
    if (!res?.ok) { useToasts.getState().push(res?.error || 'Could not change the issue desk', 'error'); return }
    await useRepos.getState().load()
  }

  function pickBranch(value: string) {
    setCreateError('')
    if (value === CREATE) { setNewBranch('beta'); return }
    setNewBranch(null)
    setBranch(value)
    void save({ branch: value })
  }

  async function createBranch() {
    const name = (newBranch ?? '').trim()
    if (!repo || !name || creating) return
    setCreating(true)
    setCreateError('')
    try {
      const res = await api.createBranch(repo.slug, name)
      const made = res?.ok ? res.branch : undefined
      if (!made) { setCreateError(res?.error || 'Could not create the branch'); return }
      setBranches((all) => (all ?? []).includes(made) ? all : [...(all ?? []), made])
      setBranch(made)
      setNewBranch(null)
      await save({ branch: made })
    } catch {
      setCreateError('Could not reach Glyph')
    } finally {
      setCreating(false)
    }
  }

  async function huntNow() {
    if (!repo || triggeringHunt) return
    setTriggeringHunt(true)
    try {
      const res = await api.triggerHunt(repo.slug)
      if (!res?.ok) {
        useToasts.getState().push(res?.error || 'Could not start bug hunt', 'error')
        return
      }
      if (res.status) setHuntStatus(res.status)
      useToasts.getState().push(
        res.busy ? 'Bug hunt queued — starts as soon as the current run finishes' : 'Bug hunt started',
        'success',
      )
    } finally {
      setTriggeringHunt(false)
    }
  }

  // On the repository's default branch Glyph never merges: Fix opens PRs and a person merges them.
  const prsOnly = !!repo && !!branch && branch === repo.default_branch

  // A part not linked to its GitHub repository links first — from its own git remote, nothing typed.
  async function turnOn(next: 'investigate' | 'fix' | 'autopilot') {
    if (repo) { await save({ mode: next }); return }
    const res = await api.linkRepos(projectId)
    if (res?.no_remote?.includes(part.name)) { setNote('no GitHub remote — this part can only be Off'); return }
    if (res?.missing?.includes(part.name)) { setNote('folder not found — this part can only be Off'); return }
    if (!res?.ok) { setNote(res?.error || 'could not link this part to GitHub'); return }
    await Promise.all([useParts.getState().load(projectId), useRepos.getState().load()])
    setNote('linked to GitHub — pick the branch Glyph works on, then Investigate')
  }

  return (
    <div className="flex flex-col gap-1.5 text-[11px] text-[var(--muted)]">
      <div className="flex items-center gap-1.5 flex-wrap">
        <span className="w-16">Mode</span>
        <Pill active={mode === 'off'} onClick={() => void save({ mode: 'off' })}>Off</Pill>
        <Pill active={mode === 'investigate'} disabled={!!repo && !branch}
              title={repo && !branch ? 'Pick the branch Glyph works on first' : 'Investigate this repository’s issues'}
              onClick={() => void turnOn('investigate')}>Investigate</Pill>
        <Pill active={mode === 'fix'} disabled={!!repo && !branch}
              title={repo && !branch ? 'Pick the branch Glyph works on first'
                : prsOnly ? 'Fix the issues people open and open PRs — a person merges into the default branch'
                  : 'Fix the issues people open: investigate, fix, test, merge, deploy beta and test there'}
              onClick={() => void turnOn('fix')}>{prsOnly ? 'Fix issues (PRs only)' : 'Fix issues'}</Pill>
        <Pill active={mode === 'autopilot'} disabled={!!repo && !branch}
              title={repo && !branch ? 'Pick the branch Glyph works on first'
                : 'Fix issues — and when nothing waits, Glyph uses the part on beta itself and files the bugs it proves'}
              onClick={() => void turnOn('autopilot')}>Autopilot</Pill>
      </div>
      {repo && (
        <>
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="w-16">Issues</span>
            <Pill active={scope === 'all'} onClick={() => void save({ scope: 'all' })}>All open</Pill>
            <Pill active={scope === 'new'} onClick={() => void save({ scope: 'new' })}>New from now on</Pill>
          </div>
          <label className="flex items-center gap-1.5">
            <span className="w-16">Works on</span>
            <Select aria-label="Works on" className="py-0.5 text-[11px]" value={newBranch === null ? branch : CREATE}
                    disabled={creating} onChange={(e) => pickBranch(e.target.value)}>
              <option value="">(pick a branch)</option>
              {(branches ?? []).map((b) => <option key={b} value={b}>{b}</option>)}
              {branches && <option value={CREATE}>+ Create a branch…</option>}
            </Select>
          </label>
          {newBranch !== null && (
            <form className="flex items-center gap-1.5 flex-wrap"
                  onSubmit={(e) => { e.preventDefault(); void createBranch() }}>
              <span className="w-16" />
              <span className="w-36">
                <Input aria-label="New branch" value={newBranch} autoFocus disabled={creating}
                       onChange={(e) => setNewBranch(e.target.value)} />
              </span>
              <span>from {repo.default_branch}</span>
              <Button type="submit" disabled={creating || !newBranch.trim()}>{creating ? 'Creating…' : 'Create'}</Button>
              <Button type="button" variant="subtle" disabled={creating}
                      onClick={() => { setNewBranch(null); setCreateError('') }}>Cancel</Button>
              {createError && <span role="alert" className="w-full text-[var(--warn)]">{createError}</span>}
            </form>
          )}
        </>
      )}
      {hunt && <div className="text-[var(--faint)]">Last hunted {ago(hunt.last_at)}: {hunt.result}</div>}
      {repo && mode === 'autopilot' && (
        <div className="flex flex-wrap items-center gap-2 text-[var(--faint)]">
          {huntStatus && (
            <span className={huntStatus.state === 'capped' || huntStatus.state === 'blocked' ? 'text-[var(--warn)]' : ''}>
              {huntStatus.reason}
              {huntStatus.next_at ? ` (until ${clockTime(huntStatus.next_at)})` : ''}
              {huntStatus.areas_total ? ` · ${huntStatus.areas_done ?? 0}/${huntStatus.areas_total} areas` : ''}
            </span>
          )}
          <Button
            type="button"
            variant="subtle"
            disabled={triggeringHunt || huntStatus?.state === 'running' || huntStatus?.state === 'capped'}
            onClick={() => void huntNow()}
          >
            {huntStatus?.state === 'running' ? 'Hunting…' : triggeringHunt ? 'Starting…' : 'Hunt now'}
          </Button>
        </div>
      )}
      {mode === 'autopilot' && prsOnly && (
        <div className="text-[var(--faint)]">
          Default branch ({branch}) — PRs wait for you to merge. Pick a working branch for auto-merge.
        </div>
      )}
      {note && <div className="text-[var(--faint)]">{note}</div>}
    </div>
  )
}

function clockTime(seconds: number): string {
  const d = new Date(seconds * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function ago(seconds: number): string {
  const s = Math.max(0, Date.now() / 1000 - seconds)
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min ago`
  if (s < 48 * 3600) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} days ago`
}

// The project's models for the issue desk, each inherit (Settings → Models) or one model: the Worker
// investigates and fixes, the Tester tests a fix before it merges and never edits.
function DeskModel({ projectId, label, inherit, field, saveRef }: {
  projectId: string; label: string; inherit: string
  field: 'desk_worker_model' | 'desk_tester_model'; saveRef: (projectId: string, ref: string) => Promise<void>
}) {
  const listing = useChatModels((s) => s.listing)
  const value = useProjects((s) => s.projects.find((p) => p.id === projectId)?.[field] ?? '')
  useEffect(() => { void useChatModels.getState().load() }, [])

  async function choose(ref: string) {
    await saveRef(projectId, ref)
    useProjects.setState((s) => ({
      projects: s.projects.map((p) => (p.id === projectId ? { ...p, [field]: ref } : p)),
    }))
  }

  return (
    <label className="flex items-center gap-1.5 text-[11px] text-[var(--muted)]">
      <span>{label}</span>
      <Select aria-label={label} className="py-0.5 text-[11px]" value={value}
              onChange={(e) => void choose(e.target.value)}>
        <option value="">{inherit}</option>
        {(listing?.servers ?? []).map((s) => (
          <optgroup key={s.id} label={s.name}>
            {s.models.map((m) => <option key={m.ref} value={m.ref}>{m.id}</option>)}
          </optgroup>
        ))}
      </Select>
    </label>
  )
}

export function DeskWorker({ projectId }: { projectId: string }) {
  return <DeskModel projectId={projectId} label="Worker" inherit="inherit · Execution" field="desk_worker_model"
                    saveRef={(id, ref) => api.setProjectWorker(id, ref)} />
}

export function DeskTester({ projectId }: { projectId: string }) {
  return <DeskModel projectId={projectId} label="Tester" inherit="inherit · Verification" field="desk_tester_model"
                    saveRef={(id, ref) => api.setProjectTester(id, ref)} />
}
