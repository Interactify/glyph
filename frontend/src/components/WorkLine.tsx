import { useEffect, useState } from 'react'
import { api, type WorkBranchPart } from '../lib/api'
import { Button } from './ui/Button'
import { useToasts } from '../store/toasts'

/**
 * The branch autopilot works on — a release line like `beta`.
 *
 * Without one, a shift in ship mode merges every passed fix into each repository's default branch,
 * one PR at a time, and there is nowhere to test the accumulated work before it reaches production.
 * Naming a line moves only where the work lands: each fix is still cut on its own branch, gated
 * locally and opened as its own PR — the PR just targets the line.
 *
 * Two things are shown per repository on purpose. Whether the branch is THERE, because one project
 * is several repositories and a release branch is a decision about how each of them ships — Glyph
 * reports a missing one and offers to create it, it never invents it. And how far the line has run
 * AHEAD of the default branch, because a release line nobody merges back is the failure this
 * feature invites, and it is invisible unless something counts it.
 */
export function WorkLine({ projectId }: { projectId: string | null }) {
  const [branch, setBranch] = useState('')
  const [parts, setParts] = useState<WorkBranchPart[]>([])
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!projectId) return
    let cancelled = false
    api.getAutopilotWorkBranch(projectId).then((res) => {
      if (cancelled || !res?.ok) return
      setBranch(res.branch || '')
      setParts(res.parts || [])
    }).catch(() => {})
    return () => { cancelled = true }
  }, [projectId])

  async function save(next: string, create = false) {
    if (!projectId) return
    setBusy(true)
    try {
      const res = await api.setAutopilotWorkBranch(projectId, next, create)
      if (!res?.ok) { useToasts.getState().push('Could not set the working line', 'error'); return }
      setBranch(res.branch)
      setParts(res.parts || [])
      setEditing(false)
      // A line that only exists in the clone is not a base GitHub can accept, so a push that
      // failed has to be said out loud — otherwise the next delivered fix discovers it instead.
      if (res.problems?.length) {
        useToasts.getState().push(res.problems.join(' · '), 'error')
      } else if (res.created?.length) {
        useToasts.getState().push(`Created '${res.branch}' in ${res.created.join(', ')}`, 'success')
      } else if (res.branch) {
        useToasts.getState().push(`Autopilot works on '${res.branch}'`, 'success')
      } else {
        useToasts.getState().push("Autopilot works on each repository's own branch", 'info')
      }
    } finally {
      setBusy(false)
    }
  }

  // "There" means on GitHub as well as in the clone: a local-only line cannot be a PR base.
  async function release(names: string[]) {
    if (!projectId) return
    setBusy(true)
    try {
      const res = await api.releaseWorkBranch(projectId, names)
      if (res.problems?.length) useToasts.getState().push(res.problems.join(' · '), 'error')
      if (res.opened?.length) {
        useToasts.getState().push(
          `Release PR opened for ${res.opened.map((o) => o.part || 'the repository').join(', ')}`,
          'success')
      } else if (!res.problems?.length) {
        useToasts.getState().push(res.note || res.error || 'Nothing to release', 'info')
      }
      const fresh = await api.getAutopilotWorkBranch(projectId)
      if (fresh?.ok) setParts(fresh.parts || [])
    } finally {
      setBusy(false)
    }
  }

  const missing = parts.filter((p) => !p.exists || !p.on_remote)
  const ahead = parts.reduce((n, p) => n + (p.ahead || 0), 0)
  // Readiness is per repository. One that lacks the line on GitHub is named below and keeps its own
  // Create/Push control; it does not hold back a release of the repositories that have their work
  // there. The release is sent by name, so it covers exactly what the button counts.
  const ready = parts.filter((p) => p.exists && p.on_remote && (p.ahead || 0) > 0)
  const readyAhead = ready.reduce((n, p) => n + p.ahead, 0)
  const readyNames = ready.map((p) => p.part || 'this repository').join(', ')

  if (editing) {
    return (
      <span className="flex items-center gap-1.5 text-[11px]" style={{ color: 'var(--muted)' }}>
        <input
          autoFocus
          aria-label="Branch autopilot works on"
          className="px-1.5 py-0.5 rounded border bg-transparent text-[11px]"
          style={{ borderColor: 'var(--border)', color: 'var(--text)', width: '10rem' }}
          placeholder="e.g. beta — blank for default"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') save(draft.trim()); if (e.key === 'Escape') setEditing(false) }}
        />
        <Button variant="primary" size="sm" disabled={busy} onClick={() => save(draft.trim())}>Use</Button>
        <Button variant="subtle" size="sm" disabled={busy} onClick={() => setEditing(false)}>Cancel</Button>
      </span>
    )
  }

  return (
    <span className="flex items-center gap-1.5 text-[11px]" style={{ color: 'var(--muted)' }}>
      <span title="Fixes are cut from this branch and their PRs target it, so you can test everything before merging to production">
        {branch
          ? <>Working on <strong style={{ color: 'var(--text)' }}>{branch}</strong>
              {ahead > 0 && <> · {ahead} commit{ahead === 1 ? '' : 's'} to test and merge</>}</>
          : <>Working on each repository&apos;s default branch</>}
      </span>
      <Button variant="subtle" size="sm" disabled={!projectId || busy}
        onClick={() => { setDraft(branch); setEditing(true) }}>
        {branch ? 'Change' : 'Choose branch'}
      </Button>
      {/* The step the line exists for. Without it the line is a one-way street and the count above
          is a warning about a dead end rather than a way out of it. A PR, never a merge: this is
          where the work reaches production. */}
      {branch && ready.length > 0 && (
        <Button variant="primary" size="sm" disabled={busy} onClick={() => release(ready.map((p) => p.part))}
          title={`Open a PR from '${branch}' into the default branch of ${readyNames} — the release step`}>
          Release {readyAhead} commit{readyAhead === 1 ? '' : 's'}{missing.length ? ` in ${readyNames}` : ''}
        </Button>
      )}
      {missing.length > 0 && (
        <>
          <span style={{ color: 'var(--warning, var(--accent))' }}>
            {missing.every((p) => p.exists) ? 'not on GitHub in ' : 'missing in '}
            {missing.map((p) => p.part || 'this repository').join(', ')}
          </span>
          <Button variant="subtle" size="sm" disabled={busy} onClick={() => save(branch, true)}
            title={`Create '${branch}' off each repository's default branch and push it, so PRs can target it`}>
            {missing.every((p) => p.exists) ? 'Push it' : 'Create it'}
          </Button>
        </>
      )}
    </span>
  )
}
