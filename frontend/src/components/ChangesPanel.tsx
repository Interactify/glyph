import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, type MergeOffer, type SourceControlRepo } from '../lib/api'
import { useSourceControl } from '../store/sourceControl'
import { useToasts } from '../store/toasts'
import { Button, Textarea } from './ui'
import { Icon } from './Icon'
import { confirmAction } from '../store/confirm'
import { FileDiff, readMode, saveMode, type DiffMode } from './FileDiff'

// The Changes tab (26/9): what the status bar's `⎇ master · 5 changed` is about, read without leaving
// Glyph. The person said they had to open another program to see what changed and whether it was
// fine to commit. So: the files on the left, the chosen file's change on the right, a message you
// can have written from the change, and Commit for the files you tick. A tab you open when you want
// it — not a strip in the conversation, which they found already had too much in it.
//
// Discard lives here and not in the bar: here the change is on screen, so it is work someone has
// read. And it is a Set aside of just those files (sourcecontrol.discard_files) — the bar lists it
// as "Discarded by you" with Put back, because the agent may have made it, and a wrong press must
// not cost anyone their work.
//
// The change is drawn as an editor draws it (FileDiff): the whole file, line numbers, the added
// lines green and the removed ones red in place — or only the changes, with the rest folded.

type Diff = { path: string; code: string; diff: string; binary: boolean; truncated: boolean }
type Pick = { root: string; path: string }
type Busy = 'suggest' | 'commit' | 'push' | 'discard' | 'merge' | ''

/** The merge button's text: it says exactly what will happen, route included. */
export function mergeLabel(m: MergeOffer): string {
  return m.route === 'github' ? `Merge into ${m.default_branch} (via a pull request on GitHub)`
    : `Merge into ${m.default_branch}`
}

/** What the server said, when it said nothing in `error`: FastAPI answers a route it does not
 *  know with `{detail: "Method Not Allowed"}` — the sign of a server older than this page — and a
 *  generic line in its place is how "Nothing was discarded" hid a missing restart. */
export function answerOf(res: { error?: string }, fallback: string): string {
  if (res.error) return res.error
  const detail = (res as { detail?: unknown }).detail
  if (detail === 'Method Not Allowed' || detail === 'Not Found') {
    return `${fallback}: the running Glyph does not know this action yet — restart Glyph`
  }
  return typeof detail === 'string' && detail ? `${fallback}: ${detail}` : fallback
}

export function DiffView({ diff, error, mode, onMode }: {
  diff: Diff | null; error?: string; mode: DiffMode; onMode: (m: DiffMode) => void
}) {
  if (error) return <div className="p-4 text-sm text-[var(--warn)]">Could not show this file's change: {error}</div>
  if (!diff) return <div className="p-4 text-sm text-[var(--faint)]">Pick a file to see what changed in it.</div>
  if (diff.binary) return <div className="p-4 text-sm text-[var(--muted)]">{diff.path} is a binary file — its bytes are not shown.</div>
  return (
    <>
      <FileDiff diff={diff.diff} mode={mode} onMode={onMode} />
      {diff.truncated && <div className="px-4 py-2 text-[11px] text-[var(--warn)]">The change is longer than shown — the rest is cut.</div>}
    </>
  )
}

export function ChangesPanel({ projectId }: { projectId: string | null }) {
  const repos = useSourceControl((s) => s.repos)
  const setRepos = useSourceControl((s) => s.setRepos)
  const [pick, setPick] = useState<Pick | null>(null)
  const [diff, setDiff] = useState<Diff | null>(null)
  const [diffError, setDiffError] = useState('')
  // Per repository: which files are ticked (all, until you untick one) and the message you edited.
  const [unticked, setUnticked] = useState<Record<string, string[]>>({})
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState<Record<string, Busy>>({})
  const [mode, setMode] = useState<DiffMode>(readMode)
  const changeMode = (m: DiffMode) => { setMode(m); saveMode(m) }

  const refresh = useCallback(async () => {
    if (!projectId) return
    try {
      const r = await api.sourceControl(projectId)
      if (r.ok) setRepos(r.repos)
    } catch { /* the bar's poll will try again */ }
  }, [projectId, setRepos])
  useEffect(() => { void refresh() }, [refresh])

  // What a Discard took is listed where it was discarded, with Put back — not only in the bar.
  const discardedIn = (r: SourceControlRepo) => (r.set_aside ?? []).filter((a) => a.discarded)
  const withFiles = useMemo(() => repos.filter((r) => r.files.length > 0 || r.ahead > 0 || !!r.merge
    || (r.set_aside ?? []).some((a) => a.discarded)), [repos])

  // The first file, once, so the tab opens on a change rather than on an empty right half.
  useEffect(() => {
    if (pick && repos.some((r) => r.root === pick.root && r.files.some((f) => f.path === pick.path))) return
    const first = repos.find((r) => r.files.length > 0)
    setPick(first ? { root: first.root, path: first.files[0].path } : null)
  }, [repos, pick])

  useEffect(() => {
    if (!projectId || !pick) { setDiff(null); setDiffError(''); return }
    let live = true
    api.sourceControlDiff(projectId, pick.root, pick.path, true).then((d) => {
      if (!live) return
      setDiff(d.ok ? { path: d.path || pick.path, code: d.code || '', diff: d.diff || '',
                       binary: !!d.binary, truncated: !!d.truncated } : null)
      // A failure says so: "pick a file" under a picked file reads as nothing having changed.
      setDiffError(d.ok ? '' : (d.error || (d as { detail?: string }).detail || 'Glyph did not answer'))
    }).catch(() => { if (live) { setDiff(null); setDiffError('could not reach Glyph') } })
    return () => { live = false }
  }, [projectId, pick])

  const ticked = (r: SourceControlRepo) => r.files.map((f) => f.path).filter((p) => !(unticked[r.root] ?? []).includes(p))
  const toggle = (root: string, path: string) => setUnticked((u) => {
    const cur = u[root] ?? []
    return { ...u, [root]: cur.includes(path) ? cur.filter((p) => p !== path) : [...cur, path] }
  })
  const message = (r: SourceControlRepo) => drafts[r.root] ?? r.message
  const setBusyFor = (root: string, what: Busy) => setBusy((b) => ({ ...b, [root]: what }))

  async function suggest(r: SourceControlRepo) {
    if (!projectId) return
    setBusyFor(r.root, 'suggest')
    try {
      const res = await api.sourceControlSuggest(projectId, r.root, ticked(r))
      if (res.ok && res.message) setDrafts((d) => ({ ...d, [r.root]: res.message! }))
      else useToasts.getState().push(answerOf(res, 'No message was suggested'), 'error')
    } catch {
      useToasts.getState().push('Could not reach Glyph to suggest a message', 'error')
    } finally { setBusyFor(r.root, '') }
  }

  async function commit(r: SourceControlRepo) {
    if (!projectId) return
    setBusyFor(r.root, 'commit')
    try {
      const res = await api.sourceControlCommit(projectId, r, message(r), ticked(r))
      if (res.ok) {
        useToasts.getState().push(`Committed ${res.committed?.length ?? ticked(r).length} file(s) to ${res.branch ?? r.branch}`, 'success')
        setDrafts((d) => { const n = { ...d }; delete n[r.root]; return n })
        setUnticked((u) => ({ ...u, [r.root]: [] }))
        await refresh()
      } else useToasts.getState().push(answerOf(res, 'The commit failed'), 'error')
    } catch {
      useToasts.getState().push('Could not reach Glyph to commit', 'error')
    } finally { setBusyFor(r.root, '') }
  }

  async function discard(r: SourceControlRepo, paths: string[]) {
    if (!projectId || paths.length === 0) return
    const one = paths.length === 1
    const ok = await confirmAction({
      title: one ? `Discard the changes to ${paths[0]}?` : `Discard the changes to ${paths.length} files?`,
      body: (one ? 'The file goes back to how it is in the last commit. ' : 'They go back to how they are in the last commit. ')
        + 'Nothing is thrown away: the changes are kept aside, and Put back in the changes bar brings them back.',
      confirmLabel: 'Discard',
      danger: true,
    })
    if (!ok) return
    setBusyFor(r.root, 'discard')
    try {
      const res = await api.sourceControlDiscard(projectId, r.root, paths)
      if (res.ok) {
        useToasts.getState().push(`Discarded ${one ? paths[0] : `${paths.length} files`} — Put back in the changes bar brings ${one ? 'it' : 'them'} back`, 'success')
        setUnticked((u) => ({ ...u, [r.root]: (u[r.root] ?? []).filter((p) => !paths.includes(p)) }))
        await refresh()
      } else useToasts.getState().push(answerOf(res, 'Nothing was discarded'), 'error')
    } catch {
      useToasts.getState().push('Could not reach Glyph to discard', 'error')
    } finally { setBusyFor(r.root, '') }
  }

  async function putBack(r: SourceControlRepo, token: string) {
    if (!projectId) return
    try {
      const res = await api.sourceControlPutBack(projectId, r, token)
      // A put-back that conflicts keeps the stash; the server's words say where the work still is.
      if (res.ok) { useToasts.getState().push('The changes are back in the working tree', 'success'); await refresh() }
      else useToasts.getState().push(answerOf(res, 'Could not put the changes back'), 'error')
    } catch {
      useToasts.getState().push('Could not reach Glyph to put the changes back', 'error')
    }
  }

  async function push(r: SourceControlRepo) {
    if (!projectId) return
    setBusyFor(r.root, 'push')
    try {
      const res = await api.sourceControlPush(projectId, r)
      if (res.ok) { useToasts.getState().push(`Pushed ${res.pushed ?? r.ahead} commit(s) to ${res.upstream ?? r.upstream}`, 'success'); await refresh() }
      else useToasts.getState().push(answerOf(res, 'The push failed'), 'error')
    } catch {
      useToasts.getState().push('Could not reach Glyph to push', 'error')
    } finally { setBusyFor(r.root, '') }
  }

  async function merge(r: SourceControlRepo, m: MergeOffer) {
    if (!projectId) return
    const github = m.route === 'github'
    const ok = await confirmAction({
      title: `Merge ${m.branch} into ${m.default_branch}?`,
      body: github
        ? `Glyph pushes ${m.branch} to GitHub, opens a pull request into ${m.default_branch} (or uses the one already open) and merges it. `
          + (m.own_branch ? "(Glyph's own branch — its remote copy is updated to match.) " : '')
          + `Your checkout stays on ${m.branch}.`
        : `${m.default_branch} is moved forward to ${m.branch} on this machine — nothing is pushed. `
          + `Your checkout and any uncommitted changes are not touched; you stay on ${m.branch}.`,
      confirmLabel: 'Merge',
    })
    if (!ok) return
    setBusyFor(r.root, 'merge')
    try {
      const res = await api.sourceControlMerge(projectId, r.root, m.branch, m.sha)
      if (res.ok) {
        const where = res.pr_url ? ` — ${res.pr_url}` : ''
        useToasts.getState().push(`Merged ${m.branch} into ${m.default_branch}${where}`, 'success')
        if (res.note) useToasts.getState().push(res.note, 'warning')
        await refresh()
      } else {
        const link = res.pr_url ? ` (${res.pr_url})` : ''
        useToasts.getState().push(answerOf(res, 'Nothing was merged') + link, 'error')
      }
    } catch {
      useToasts.getState().push('Could not reach Glyph to merge', 'error')
    } finally { setBusyFor(r.root, '') }
  }

  if (!projectId) return <div className="p-6 text-sm text-[var(--faint)]">Open a project to see its changes.</div>
  if (repos.length === 0) return <div className="p-6 text-sm text-[var(--faint)]">This project has no git repository.</div>
  if (withFiles.length === 0) return <div className="p-6 text-sm text-[var(--faint)]">Nothing uncommitted — the working tree is clean.</div>

  return (
    <div className="flex-1 flex min-h-0 min-w-0" data-testid="changes-panel">
      <aside className="w-80 shrink-0 border-r border-[var(--border)] overflow-y-auto">
        {withFiles.map((r) => {
          const picked = ticked(r)
          const b = busy[r.root] || ''
          return (
            <section key={r.root} className="border-b border-[var(--border-soft)] pb-3">
              <header className="px-3 pt-3 pb-1 flex items-center gap-2 text-[12px]">
                <Icon name="branch" size={12} />
                <span className="text-[var(--text)] truncate">{r.part || r.root.split('/').pop()}</span>
                <span className="text-[var(--faint)] truncate">⎇ {r.branch}</span>
              </header>
              <ul>
                {r.files.map((f) => {
                  const on = pick?.root === r.root && pick.path === f.path
                  return (
                    <li key={f.path} className={`group flex items-center gap-2 px-3 py-0.5 text-[12px] ${on ? 'bg-[var(--panel)]' : ''}`}>
                      <input type="checkbox" aria-label={`Include ${f.path}`} checked={picked.includes(f.path)}
                             onChange={() => toggle(r.root, f.path)} />
                      <code className="sys w-5 shrink-0 text-[var(--faint)]">{f.code.trim() || 'M'}</code>
                      <button className="truncate text-left hover:text-[var(--text)]" title={f.path}
                              style={{ color: on ? 'var(--text)' : 'var(--muted)' }}
                              onClick={() => setPick({ root: r.root, path: f.path })}>{f.path}</button>
                      <button type="button" aria-label={`Discard ${f.path}`} title="Discard this file's changes (kept aside — Put back brings them back)"
                              disabled={!!b} onClick={() => discard(r, [f.path])}
                              className="ml-auto shrink-0 text-[var(--faint)] hover:text-[var(--danger)] disabled:opacity-40">
                        <Icon name="refresh" size={12} />
                      </button>
                    </li>
                  )
                })}
              </ul>
              {r.files.length > 0 && (
                <div className="px-3 pt-2 flex flex-col gap-2">
                  <Textarea aria-label="Commit message" rows={4} value={message(r)}
                            onChange={(e) => setDrafts((d) => ({ ...d, [r.root]: e.target.value }))} />
                  <div className="flex gap-2 flex-wrap">
                    <Button size="sm" variant="ghost" disabled={!!b || picked.length === 0} onClick={() => suggest(r)}
                            title="Have the model write the message from what these files' changes actually are">
                      {b === 'suggest' ? 'Writing…' : 'Suggest message'}
                    </Button>
                    <Button size="sm" disabled={!!b || r.detached || picked.length === 0 || !message(r).trim()}
                            onClick={() => commit(r)}
                            title="Commits the ticked files on this branch, with your git identity and your hooks. Nothing else happens.">
                      {b === 'commit' ? 'Committing…' : `Commit ${picked.length} to ${r.branch}`}
                    </Button>
                    <Button size="sm" variant="ghost" disabled={!!b || picked.length === 0} onClick={() => discard(r, picked)}
                            title="Puts the ticked files back to the last commit. The changes are kept aside, and Put back in the changes bar brings them back.">
                      {b === 'discard' ? 'Discarding…' : `Discard ${picked.length}`}
                    </Button>
                  </div>
                </div>
              )}
              {discardedIn(r).length > 0 && (
                <ul className="px-3 pt-2 flex flex-col gap-1" aria-label="Discarded">
                  {discardedIn(r).map((a) => (
                    <li key={a.token} className="flex items-center gap-2 text-[11px] text-[var(--muted)]">
                      <span className="truncate">Discarded — <code className="sys text-[var(--faint)]">{a.discarded}</code></span>
                      <Button size="sm" variant="subtle" className="ml-auto shrink-0" onClick={() => putBack(r, a.token)}
                              title="Puts these changes back in the working tree">
                        <Icon name="refresh" size={12} /> Put back
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
              {r.ahead > 0 && (
                <div className="px-3 pt-2">
                  <Button size="sm" variant="ghost" disabled={!!b} onClick={() => push(r)}>
                    {b === 'push' ? 'Pushing…' : `Push ${r.ahead} to ${r.upstream}`}
                  </Button>
                </div>
              )}
              {r.merge && (
                <div className="px-3 pt-2 flex flex-col gap-1.5 text-[12px]" data-testid="merge-offer">
                  <span className="text-[var(--muted)]">
                    <strong className="text-[var(--text)]">{r.merge.branch}</strong> has {r.merge.ahead}{' '}
                    {r.merge.ahead === 1 ? "commit that isn't" : "commits that aren't"} in{' '}
                    <strong className="text-[var(--text)]">{r.merge.default_branch}</strong> yet.
                  </span>
                  {!r.merge.allowed && r.merge.reason && (
                    <span className="text-[11px] text-[var(--warn)]">{r.merge.reason}</span>
                  )}
                  <div>
                    <Button size="sm" variant="ghost" disabled={!!b || !r.merge.allowed}
                            aria-label={mergeLabel(r.merge)} title={r.merge.allowed ? undefined : r.merge.reason}
                            onClick={() => { if (r.merge) void merge(r, r.merge) }}>
                      <Icon name="branch" size={12} /> {b === 'merge' ? 'Merging…' : mergeLabel(r.merge)}
                    </Button>
                  </div>
                </div>
              )}
            </section>
          )
        })}
      </aside>
      <div className="flex-1 min-w-0 min-h-0 flex flex-col">
        {pick && (
          <div className="px-3 py-2 border-b border-[var(--border-soft)] text-[12px] text-[var(--muted)] flex items-center gap-2 min-w-0">
            <code className="sys truncate">{pick.path}</code>
            <Button size="sm" variant="ghost" className="ml-auto shrink-0"
                    disabled={!!busy[pick.root]}
                    onClick={() => { const r = repos.find((x) => x.root === pick.root); if (r) void discard(r, [pick.path]) }}
                    title="Puts this file back to the last commit. The change is kept aside, and Put back in the changes bar brings it back.">
              <Icon name="refresh" size={12} /> Discard file
            </Button>
          </div>
        )}
        <DiffView diff={diff} error={diffError} mode={mode} onMode={changeMode} />
      </div>
    </div>
  )
}
