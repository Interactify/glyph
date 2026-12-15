import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type SourceControlRepo } from '../lib/api'
import type { PaletteAction } from '../lib/commands'
import { Button, INPUT } from './ui'
import { Icon } from './Icon'
import { useToasts } from '../store/toasts'
import { useSourceControl } from '../store/sourceControl'
import { useReturnFocus } from './useReturnFocus'

// The source-control view the product owner asked for, and NOT the 23rd panel they said the app
// already has too many of. Both are answered by the same observation: uncommitted changes are only
// interesting when there are any. So this is ONE item in the status bar — `⎇ <branch> · N changed` —
// that appears when a repository has something waiting and is absent — entirely, not collapsed —
// when it does not. Pressing it opens a popover, upward like the context bill, holding everything
// below. (It was a strip above the status bar until the person said it "fylder bare og er i vejen":
// a whole row of chrome for something they look at now and then. The decisions stayed controls; they
// stopped taking a row. ⌘K reaches them too — see `sourceControlActions`.)
//
// It differs from the same three buttons in an editor in one way that changes the design. In VS
// Code you made the changes and know what they were. Here the AGENT may have made them, possibly
// while you were out, so `git checkout --` is not offered: discarding would throw away work nobody
// has read. Setting the work aside (a marked `git stash`) reaches the same place — the tree goes
// clean — and is recoverable, so it is the default. What makes "recoverable" true is being told
// where it went, which is why a set-aside leaves the ref and the command on screen — and why the
// work stays LISTED here afterwards, with a Put back button. Setting it aside is what empties the
// tree, so without that list the row vanishes at the exact moment the work needs somewhere to be,
// and it survives only in `git stash list`: out of sight, which for a person's uncommitted work is
// the same harm as lost.
//
// On the branch: there is no branch picker. Creating or switching one moves the shared checkout
// that the engine, any running session and the autopilot are all standing in, and a bar present on
// every screen must not do that. What it does instead is NAME the branch on the button — "Commit
// to master" — which is exactly what was missing the week a secrets cleanup was left sitting on an
// unrelated feature branch. When the changes do not belong on this branch, Set aside is the way
// out: the tree goes clean, the work is kept, and you pop it where it belongs.

// Long enough that a project of several repositories is not running `git status` continuously,
// short enough that a fix run's output shows up while you are looking at the screen.
const POLL_MS = 15000

type Note = { tone: 'success' | 'info' | 'error'; text: string }
const NOTE_COLOR: Record<Note['tone'], string> = {
  success: 'var(--success)', info: 'var(--muted)', error: 'var(--warn)',
}

/** Whether this repository has anything for a person to do. The item's entire presence test.
 *
 * `ahead` is in it because a commit made from here empties the file list, and a bar that vanished
 * at that moment would take the Push button with it before it could be pressed. Work SET ASIDE is
 * in it for a stronger reason: setting it aside is what empties the tree, so the row would vanish
 * at the very moment the work needs somewhere to be listed — and a stash nobody can see is a stash
 * nobody gets back.
 *
 * `unpublished` closes the hole those two left between them. A branch with no upstream is not ahead
 * of anything, so committing from this bar onto a fresh branch emptied the file list and left
 * `ahead` at 0 — the row disappeared, carrying an unpublished commit out of sight. Measured on the
 * owner's machine: `chore/secrets-out-of-source`, one commit, no upstream, no row. */
export function waiting(r: SourceControlRepo): boolean {
  return r.files.length > 0 || r.ahead > 0 || (r.unpublished ?? 0) > 0
    || (r.set_aside?.length ?? 0) > 0
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`
}

/** The item's own words: which branch, and the one thing holding it open. Several repositories are
 *  counted rather than named — the popover names each of them. */
/** The item's words. With no row left, only a note holds it open — and a bare ⎇ would hide that the
 *  note may be an error (a refused push), so the item says which (final review M16). */
export function summary(rows: SourceControlRepo[], note: { tone: string } | null = null): { where: string; what: string } {
  if (!rows.length) return { where: '', what: note ? (note.tone === 'error' ? 'error' : 'note') : '' }
  const first = rows[0]
  const where = rows.length > 1 ? `${rows.length} repos`
    : first.detached ? 'detached HEAD' : first.branch
  const changed = rows.reduce((n, r) => n + r.files.length, 0)
  if (changed > 0) return { where, what: `${changed} changed` }
  // Nothing uncommitted: the same order the row's headline uses, summed across the rows.
  const ahead = rows.reduce((n, r) => n + r.ahead, 0)
  const unpublished = rows.reduce((n, r) => n + (r.unpublished ?? 0), 0)
  const aside = rows.reduce((n, r) => n + (r.set_aside?.length ?? 0), 0)
  const what = ahead > 0 ? `${ahead} to push` : unpublished > 0 ? `${unpublished} to publish`
    : `${aside} set aside`
  return { where, what }
}

/** What ⌘K offers for the repositories on screen. Each OPENS the popover on its repository — the
 *  same thing pressing the item does — and never commits, stashes or pops by itself: the person
 *  should see the branch on the button and the message in the box before anything happens. */
export function sourceControlActions(repos: SourceControlRepo[]): PaletteAction[] {
  const rows = repos.filter(waiting)
  const show = (root: string) => () => useSourceControl.getState().show(root)
  const out: PaletteAction[] = []
  for (const r of rows) {
    const where = rows.length > 1 ? ` in ${r.part || r.root}` : ''
    const keywords = ['git', 'source control', 'changes', r.part, r.branch].filter(Boolean)
    if (r.files.length > 0) {
      if (!r.detached) {
        out.push({ id: `sc-commit:${r.root}`, label: `Commit changes${where}…`, group: 'Project',
          icon: 'check', keywords: [...keywords, 'commit'], run: show(r.root) })
      }
      out.push({ id: `sc-set-aside:${r.root}`, label: `Set aside changes${where}…`, group: 'Project',
        icon: 'hourglass', keywords: [...keywords, 'stash', 'set aside'], run: show(r.root) })
    }
    for (const a of r.set_aside ?? []) {
      out.push({ id: `sc-put-back:${r.root}:${a.token}`, label: `Put back ${a.ref}${where}…`,
        group: 'Project', icon: 'refresh', keywords: [...keywords, 'stash', 'pop', 'restore'],
        run: show(r.root) })
    }
  }
  return out
}

export function SourceControlBar({ projectId }: { projectId: string | null }) {
  // In the store, not in local state: ⌘K lists what is waiting and opens this popover on a row.
  const repos = useSourceControl((s) => s.repos)
  const setRepos = useSourceControl((s) => s.setRepos)
  const openRoot = useSourceControl((s) => s.openRoot)
  const setOpenRoot = useSourceControl((s) => s.setOpenRoot)
  const popOpen = useSourceControl((s) => s.open)
  const setPopOpen = useSourceControl((s) => s.setOpen)
  const ref = useRef<HTMLDivElement>(null)
  const popRef = useRef<HTMLDivElement>(null)
  // Keyed by root, and only written when the person types: the suggestion is redrawn from the
  // server on every poll, and a draft held in the same place would be overwritten mid-sentence.
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [note, setNote] = useState<Note | null>(null)

  const refresh = useCallback(async () => {
    if (!projectId) { setRepos([]); return }
    try {
      const res = await api.sourceControl(projectId)
      setRepos(res?.repos ?? [])
    } catch {
      // A failed poll says nothing about the tree. Leaving the last known rows up beats replacing
      // them with an alarming empty bar, and the next tick corrects it.
    }
  }, [projectId, setRepos])

  useEffect(() => {
    setRepos([]); setOpenRoot(''); setPopOpen(false); setDrafts({}); setNote(null)
    void refresh()
    const t = setInterval(() => { void refresh() }, POLL_MS)
    return () => clearInterval(t)
  }, [projectId, refresh, setRepos, setOpenRoot, setPopOpen])

  // Click-away and Escape close it, as they do the context bill beside it.
  useEffect(() => {
    if (!popOpen) return
    const onDown = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setPopOpen(false) }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setPopOpen(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [popOpen, setPopOpen])

  // Into the popover when it opens — from the item or from ⌘K, where the person is on the keyboard
  // and would otherwise have to Tab across the whole screen to reach what they just asked for.
  useEffect(() => { if (popOpen) popRef.current?.focus() }, [popOpen])
  // …and back to the item when it closes.
  const triggerRef = useRef<HTMLButtonElement>(null)
  useReturnFocus(popOpen, triggerRef)

  const rows = repos.filter(waiting)
  if (!rows.length && !note) return null
  const item = summary(rows, note)
  // --danger, not the note's own --warn: the item sits on --sidebar and hovers on --accent-soft, and
  // --warn on --accent-soft is below 4.5:1 in Latte (themes.test.ts lists the pair).
  const whatTone = !rows.length && note?.tone === 'error' ? 'text-[var(--danger)]' : 'text-[var(--muted)]'

  const draftFor = (r: SourceControlRepo) => drafts[r.root] ?? r.message

  async function commit(r: SourceControlRepo) {
    if (!projectId) return
    const message = draftFor(r)
    const res = await api.sourceControlCommit(projectId, r, message)
    if (!res.ok) {
      // The typing survives a refusal — a pre-commit hook that says no is something to read and
      // retry, not something to lose the message over.
      setNote({ tone: 'error', text: res.error || 'Could not commit' })
      return
    }
    setDrafts((d) => { const next = { ...d }; delete next[r.root]; return next })
    setOpenRoot('')
    setNote(null)
    // The branch is in the confirmation as well as on the button: it is the fact a person needs to
    // notice was wrong while it is still one `git reset` away from being fixed.
    const where = res.branch || r.branch
    useToasts.getState().push(res.sha ? `Committed ${res.sha} on ${where}` : `Committed on ${where}`,
                              'success')
    await refresh()
  }

  async function push(r: SourceControlRepo) {
    if (!projectId) return
    const res = await api.sourceControlPush(projectId, r)
    if (!res.ok) { setNote({ tone: 'error', text: res.error || 'Could not push' }); return }
    setNote(null)
    useToasts.getState().push(`Pushed ${plural(res.pushed ?? 0, 'commit', 'commits')} to ${res.upstream}`, 'success')
    await refresh()
  }

  async function publish(r: SourceControlRepo) {
    if (!projectId) return
    const res = await api.sourceControlPublish(projectId, r)
    if (!res.ok) {
      // In the server's words: they carry the exact `git push -u` to run when the remote refused,
      // and a generic "could not publish" would drop the one thing that is actionable.
      setNote({ tone: 'error', text: res.error || 'Could not publish the branch' })
      return
    }
    setNote(null)
    useToasts.getState().push(`Published ${res.branch} — it now tracks ${res.upstream}`, 'success')
    await refresh()
  }

  async function setAside(r: SourceControlRepo) {
    if (!projectId) return
    const res = await api.sourceControlSetAside(projectId, r)
    if (!res.ok) {
      // Passed through in the server's own words: they are the only thing carrying the stash ref,
      // and a stash nobody is told about is a stash nobody recovers.
      setNote({ tone: 'error', text: res.error || 'Could not set the changes aside' })
      return
    }
    setOpenRoot('')
    setNote({ tone: 'info', text: `Set aside — nothing is lost. It stays listed here until you put `
      + `it back, or run \`${res.recover}\` yourself.` })
    await refresh()
  }

  async function putBack(r: SourceControlRepo, token: string) {
    if (!projectId) return
    const res = await api.sourceControlPutBack(projectId, r, token)
    if (!res.ok) {
      // A pop onto a file the fix also touched conflicts, and git KEEPS the entry. Passed through
      // in the server's words because they are the only thing naming where the work still is.
      setNote({ tone: 'error', text: res.error || 'Could not put the changes back' })
      return
    }
    setNote(null)
    useToasts.getState().push('Your changes are back in the working tree', 'success')
    await refresh()
  }

  return (
    // No overflow here or on anything up to the footer: the popover opens upward (absolute
    // bottom-full) and a clipping ancestor would cut it off at the bar's top edge.
    <div ref={ref} className="relative flex items-center">
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setPopOpen(!popOpen)}
        aria-expanded={popOpen}
        aria-haspopup="dialog"
        aria-label={['Source control', [item.where, item.what].filter(Boolean).join(' · ')].filter(Boolean).join(' — ')}
        title="Uncommitted work, commits to push, and changes set aside — click to act on them"
        className="g-press flex items-center gap-1.5 rounded px-1 -mx-1 hover:bg-[var(--accent-soft)]"
      >
        <span aria-hidden="true" className="text-[var(--muted)]">⎇</span>
        {item.where && <span className="sys text-[var(--accent-2)] max-w-[14rem] truncate">{item.where}</span>}
        {item.what && <span aria-hidden="true">·</span>}
        {item.what && <span className={`sys ${whatTone}`}>{item.what}</span>}
      </button>
      {popOpen && (
        <div
          ref={popRef}
          tabIndex={-1}
          role="dialog"
          aria-label="Source control"
          // The strip's body, unchanged, in a box that opens upward. It scrolls ITSELF when a project
          // has more to show than fits; nothing between it and the footer may.
          className="absolute bottom-full right-0 mb-1 z-20 w-[30rem] max-w-[calc(100vw-1.5rem)] max-h-[70vh] overflow-y-auto whitespace-normal outline-none g-glitch-in border border-[var(--border-soft)] bg-[var(--panel)] text-[11px]"
        >
          {rows.map((r) => {
            const open = openRoot === r.root
            const changed = r.files.length
            const aside = r.set_aside ?? []
            const commits = r.commits ?? []
            const unpublished = r.unpublished ?? 0
            // Publishing is offered only where it can succeed. The server refuses the other cases and
            // says why — but a button that is always refused teaches people the bar does not work.
            const canPublish = !r.detached && !r.upstream && unpublished > 0 && Boolean(r.remote)
            // Four things can hold the bar open and the headline names whichever one is left: "0
            // commits to push" on a row that is only here for a set-aside counts the wrong thing.
            const headline = changed > 0 ? plural(changed, 'file changed', 'files changed')
              : r.ahead > 0 ? plural(r.ahead, 'commit to push', 'commits to push')
              : unpublished > 0 ? plural(unpublished, 'commit to publish', 'commits to publish')
              : plural(aside.length, 'change set aside', 'changes set aside')
            return (
              <div key={r.root} className="border-b border-[var(--border)] last:border-b-0">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-1">
                  {/* The WHOLE row opens it, and it says so with a caret. Before this the expander was
                      the four words of the count, styled as text and distinguished from a label only by
                      a hover colour — on a screen made of text, "2 files changed" simply read as a
                      label. The action buttons stay OUTSIDE this button: a button inside a button is
                      invalid, and pressing Push should not also toggle the row. */}
                  <button
                    type="button"
                    onClick={() => setOpenRoot(open ? '' : r.root)}
                    aria-expanded={open}
                    className="g-row flex min-w-0 flex-1 items-center gap-2 text-left text-[var(--text)] hover:text-[var(--accent-2)]"
                    title={open ? 'Hide what is in this repository' : 'Show what is in this repository'}
                  >
                    <span aria-hidden="true" className="w-2 shrink-0 text-[var(--faint)]">
                      {open ? '▾' : '▸'}
                    </span>
                    <Icon name="branch" size={12} />
                    {r.part && <span className="text-[var(--faint)]">{r.part}</span>}
                    <span className={changed > 0 ? '' : 'text-[var(--muted)]'}>{headline}</span>
                    <span className="text-[var(--faint)]">on</span>
                    {r.detached ? (
                      <span className="text-[var(--warn)]">a detached HEAD</span>
                    ) : (
                      <span className="sys text-[var(--accent-2)]">{r.branch}</span>
                    )}
                  </button>
                  {r.ahead > 0 && r.upstream && (
                    <Button variant="subtle" size="sm" onClick={() => push(r)}
                      title={`Push to ${r.upstream}`}>
                      <Icon name="export" size={12} />Push {r.ahead}
                    </Button>
                  )}
                  {/* A different verb, and it reads as one: this branch has never left this machine, so
                      the choice being made is to put it on the remote, not to send commits up one that
                      is already there. */}
                  {canPublish && (
                    <Button variant="subtle" size="sm" onClick={() => publish(r)}
                      title={`Creates ${r.branch} on ${r.remote} and tracks it — `
                        + `git push -u ${r.remote} ${r.branch}. This branch has never been pushed.`}>
                      <Icon name="globe" size={12} />Publish branch
                    </Button>
                  )}
                </div>
                {aside.length > 0 && (
                  // Listed on the row it left from, and taken back with a press rather than a command
                  // copied into a terminal. Only what the PERSON set aside is ever here: a fix run's own
                  // bracket is that run's to give back, and popping it from underneath would put their
                  // work into its commit.
                  <ul className="flex flex-col gap-1 px-3 pb-1">
                    {aside.map((a) => (
                      <li key={a.token} className="flex items-center gap-2">
                        <Icon name="hourglass" size={12} className="shrink-0 text-[var(--faint)]" />
                        <span className="truncate text-[var(--muted)]">
                          {a.discarded
                            ? <>Discarded by you — <code className="sys text-[var(--faint)]">{a.discarded}</code></>
                            : <>Set aside by you — <code className="sys text-[var(--faint)]">{a.ref}</code></>}
                        </span>
                        <Button variant="subtle" size="sm" className="ml-auto"
                          onClick={() => putBack(r, a.token)}
                          title="Puts these changes back in the working tree. If they conflict with what is there now, nothing is lost — the bar says where they still are.">
                          <Icon name="refresh" size={12} />Put back
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
                {open && (
                  <div className="flex flex-col gap-2 px-3 pb-2">
                    {/* Which checkout this row is. The row names the PART, and a single-repo project's
                        part name is '' — the absolute path is the only thing that always answers it,
                        and it is the one fact every row can show however little else is in it. */}
                    <code className="sys block truncate text-[10px] text-[var(--faint)]">{r.root}</code>
                    {changed === 0 && (
                      <span className="text-[var(--faint)]">
                        Nothing uncommitted — the working tree is clean.
                      </span>
                    )}
                    {changed > 0 && (
                    <ul className="max-h-32 overflow-y-auto">
                      {r.files.map((f) => (
                        <li key={f.path} className="flex items-center gap-2">
                          <code className="sys text-[var(--faint)] w-5 shrink-0">{f.code}</code>
                          <span className="truncate text-[var(--muted)]">{f.path}</span>
                        </li>
                      ))}
                    </ul>
                    )}
                    {changed > 0 && (
                      // What each file's change IS lives in the session's Changes tab, not here: this
                      // popover is a status, and a diff needs room (26/9).
                      <Button size="sm" variant="ghost" onClick={() => useSourceControl.getState().review()}
                              title="See what changed in each file, and commit from there">
                        Review changes
                      </Button>
                    )}
                    {/* What a row held open by COMMITS is actually holding. Without it, opening such a
                        row showed an empty file list and a commit box with nothing to commit — which is
                        most of why the bar read as something you could not act on. */}
                    {commits.length > 0 && (
                      <div className="flex flex-col gap-1">
                        <span className="eyebrow">
                          Not yet on {r.upstream || r.remote || 'any remote'}
                        </span>
                        <ul className="max-h-32 overflow-y-auto">
                          {commits.map((c) => (
                            <li key={c.sha} className="flex items-center gap-2">
                              <code className="sys w-14 shrink-0 text-[var(--faint)]">{c.sha}</code>
                              <span className="truncate text-[var(--muted)]">{c.subject}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {changed > 0 && (<>
                    <label className="flex flex-col gap-1">
                      <span className="eyebrow">
                        Commit message
                      </span>
                      <textarea
                        aria-label="Commit message"
                        rows={Math.min(6, draftFor(r).split('\n').length + 1)}
                        className={`${INPUT} w-full px-2 py-1.5 text-[11px]`}
                        value={draftFor(r)}
                        onChange={(e) => setDrafts((d) => ({ ...d, [r.root]: e.target.value }))}
                      />
                    </label>
                    <div className="flex flex-wrap items-center gap-2">
                      {/* No Commit button at all on a detached HEAD: the commit would be reachable from
                          nothing the moment anything moves the checkout, and Glyph's own runs move it.
                          The server refuses too — this is so the offer is never made. */}
                      {!r.detached && (
                        <Button size="sm" disabled={!draftFor(r).trim()} onClick={() => commit(r)}
                          title="Commits these files on this branch, with your git identity and your hooks. Nothing else happens.">
                          <Icon name="check" size={12} />Commit to {r.branch}
                        </Button>
                      )}
                      <Button variant="subtle" size="sm" onClick={() => setAside(r)}
                        title="Stash these changes so the tree is clean. Recoverable — the bar tells you the command that brings them back.">
                        Set aside
                      </Button>
                      <span className="text-[10px] text-[var(--faint)]">
                        {r.detached
                          ? 'On a detached HEAD a commit would belong to no branch. Set the changes '
                            + 'aside, check out the branch they belong on, and put them back.'
                          : 'Committing does not start a run.'}
                      </span>
                    </div>
                    </>)}
                  </div>
                )}
              </div>
            )
          })}
          {note && (
            // Errors stay until they are read — the same rule the toasts follow, and here it also keeps
            // the bar alive after a set-aside has left the tree clean, so the recovery command does not
            // disappear with the row that produced it.
            <div role="status" className="flex items-start gap-2 px-3 py-1 border-t border-[var(--border)]"
              style={{ color: NOTE_COLOR[note.tone] }}>
              <span className="flex-1">{note.text}</span>
              <button type="button" aria-label="Dismiss" onClick={() => setNote(null)}
                className="g-press text-[var(--faint)] hover:text-[var(--text)]">
                <Icon name="x" size={12} />
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
