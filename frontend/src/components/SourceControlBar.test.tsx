import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { SourceControlBar, sourceControlActions } from './SourceControlBar'
import { api, type SourceControlRepo } from '../lib/api'
import { useToasts } from '../store/toasts'
import { useSourceControl } from '../store/sourceControl'
vi.mock('../lib/api')

// The bar is chrome on every screen, so the two things it must never get wrong are being there when
// there is nothing to do, and doing something other than what its button says. The product owner
// asked for a source-control view and also said there are already too many panels; both are
// satisfied by the same rule — uncommitted changes are only interesting when there are any.
describe('SourceControlBar', () => {
  const repo = (over: Partial<SourceControlRepo> = {}): SourceControlRepo => ({
    part: '', root: '/repo', branch: 'master', detached: false, upstream: 'origin/master',
    ahead: 0, remote: 'origin', unpublished: 0, commits: [],
    files: [{ code: 'M', path: 'src/App.tsx' }, { code: '??', path: 'notes.md' }],
    message: 'chore: update 2 files', ...over,
  })

  /** A branch that has never been pushed, holding one commit. Measured on the owner's machine:
   *  `acme-render-v2` on `chore/secrets-out-of-source`. `ahead` is 0 — correctly, there is
   *  no upstream to be ahead OF — which is why the row was not merely un-pushable but absent. */
  const neverPushed = (over: Partial<SourceControlRepo> = {}) => repo({
    files: [], ahead: 0, upstream: '', branch: 'chore/secrets-out-of-source',
    remote: 'origin', unpublished: 1,
    commits: [{ sha: 'a11ce55', subject: 'chore: secrets out of source' }], ...over,
  })

  const aside = (over: Partial<{ token: string; ref: string; message: string }> = {}) => ({
    token: 'aec6b12a', ref: 'stash@{0}',
    message: 'glyph-set-aside aec6b12a by-hand: your uncommitted work, set aside for you set it '
           + 'aside yourself', ...over,
  })

  beforeEach(() => {
    vi.resetAllMocks()
    useToasts.setState({ toasts: [] })
  })

  /** The strip is now ONE status-bar item that opens a popover holding the same body (redesign A2
   *  Task 0). Every behaviour test below reaches the body the way a person now does: by pressing the
   *  item first. `open: false` renders without pressing it. */
  async function show(repos: SourceControlRepo[], { open = true } = {}) {
    ;(api.sourceControl as any).mockResolvedValue({ ok: true, repos })
    const utils = render(<SourceControlBar projectId="p1" />)
    // The first poll answers inside act, not after the test's next line (final review M9).
    await act(async () => { await new Promise((res) => setTimeout(res, 0)) })
    if (open) fireEvent.click(await screen.findByRole('button', { name: /^source control/i }))
    return utils
  }
  const popover = () => screen.getByRole('dialog', { name: 'Source control' })

  it('is not there at all when every repository is clean and level', async () => {
    const { container } = await show([repo({ files: [], ahead: 0 })], { open: false })
    await waitFor(() => expect(api.sourceControl).toHaveBeenCalledWith('p1'))
    expect(container).toBeEmptyDOMElement()
  })

  it('says how many files changed, and on which branch', async () => {
    await show([repo()])
    expect(await screen.findByText(/2 files changed/i)).toBeTruthy()
    expect(within(popover()).getByText(/master/)).toBeTruthy()
  })

  it('expands to the list of files', async () => {
    await show([repo()])
    const toggle = await screen.findByRole('button', { name: /2 files changed/i })
    expect(screen.queryByText('src/App.tsx')).toBeNull()
    fireEvent.click(toggle)
    expect(screen.getByText('src/App.tsx')).toBeTruthy()
    expect(screen.getByText('notes.md')).toBeTruthy()
  })

  // The whole defect: ImprovePanel's blocker card commits AND STARTS THE AUTOPILOT, so there was no
  // way to commit and stop. Asserting on `api.autopilot` alone would not have caught a fix run or a
  // sweep being kicked off instead, so this asserts on the entire client surface.
  it('commits and starts nothing else', async () => {
    ;(api.sourceControlCommit as any).mockResolvedValue({ ok: true, sha: 'abc1234', branch: 'master' })
    await show([repo()])
    fireEvent.click(await screen.findByRole('button', { name: /2 files changed/i }))
    fireEvent.click(screen.getByRole('button', { name: /commit to master/i }))
    await waitFor(() => expect(api.sourceControlCommit).toHaveBeenCalled())
    const allowed = new Set(['sourceControl', 'sourceControlCommit'])
    for (const [name, fn] of Object.entries(api as Record<string, any>)) {
      if (allowed.has(name) || typeof fn !== 'function' || !fn.mock) continue
      expect.soft(fn, `${name} was called by pressing Commit`).not.toHaveBeenCalled()
    }
  })

  it('sends the message the person edited, and the paths they were shown', async () => {
    ;(api.sourceControlCommit as any).mockResolvedValue({ ok: true, sha: 'abc1234', branch: 'master' })
    const r = repo()
    await show([r])
    fireEvent.click(await screen.findByRole('button', { name: /2 files changed/i }))
    const box = screen.getByLabelText(/commit message/i) as HTMLTextAreaElement
    expect(box.value).toBe('chore: update 2 files')          // drafted, so it is never blank
    fireEvent.change(box, { target: { value: 'fix(bar): only there when there is something' } })
    fireEvent.click(screen.getByRole('button', { name: /commit to master/i }))
    await waitFor(() => expect(api.sourceControlCommit).toHaveBeenCalledWith(
      'p1', r, 'fix(bar): only there when there is something'))
  })

  it('will not commit a message the person has emptied', async () => {
    await show([repo()])
    fireEvent.click(await screen.findByRole('button', { name: /2 files changed/i }))
    fireEvent.change(screen.getByLabelText(/commit message/i), { target: { value: '   ' } })
    expect(screen.getByRole('button', { name: /commit to master/i })).toBeDisabled()
  })

  it('offers Push only where there is an upstream and something ahead of it', async () => {
    await show([repo({ files: [], ahead: 2 })])
    expect(await screen.findByRole('button', { name: /push 2/i })).toBeTruthy()
  })

  it('has no Push button for a branch with no upstream', async () => {
    await show([repo({ upstream: '', ahead: 0 })])
    await screen.findByText(/2 files changed/i)
    expect(screen.queryByRole('button', { name: /push/i })).toBeNull()
  })

  // A commit on a detached HEAD is unreachable the moment anything moves the checkout, and Glyph's
  // own runs move it. The server refuses; the bar must not offer it in the first place.
  it('does not offer to commit onto a detached HEAD', async () => {
    await show([repo({ detached: true, branch: '' })])
    fireEvent.click(await screen.findByRole('button', { name: /2 files changed/i }))
    expect(screen.queryByRole('button', { name: /^commit/i })).toBeNull()
    expect(screen.getAllByText(/detached HEAD/i).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: /set aside/i })).toBeTruthy()
  })

  it('says where set-aside work went, and how to get it back', async () => {
    ;(api.sourceControlSetAside as any).mockResolvedValue({
      ok: true, ref: 'stash@{0}', recover: 'git stash pop stash@{0}' })
    await show([repo()])
    fireEvent.click(await screen.findByRole('button', { name: /2 files changed/i }))
    fireEvent.click(screen.getByRole('button', { name: /set aside/i }))
    expect(await screen.findByText(/git stash pop stash@\{0\}/)).toBeTruthy()
  })

  // `setaside` reports two ways of failing, and both keep the stash entry. A bar that answered
  // "done" would tell someone their tree is clean while their work is still in it — or lose the
  // only reference to where the rest of it went.
  it('keeps a refused set-aside on screen, in the words that name the stash', async () => {
    ;(api.sourceControlSetAside as any).mockResolvedValue({
      ok: false, ref: 'stash@{0}',
      error: 'only part of your uncommitted work could be set aside — M src/other.tsx and possibly '
           + 'more is still in the tree. The rest is safe in `git stash list` as stash@{0}.' })
    await show([repo()])
    fireEvent.click(await screen.findByRole('button', { name: /2 files changed/i }))
    fireEvent.click(screen.getByRole('button', { name: /set aside/i }))
    const note = await screen.findByRole('status')
    expect(note.textContent).toContain('src/other.tsx')
    expect(note.textContent).toContain('stash@{0}')
  })

  // Setting work aside EMPTIES the tree, so the row that offered the button goes away with the
  // change it took. Before this the work existed only in `git stash list` — out of sight in exactly
  // the way the bar was built to prevent, and (until the startup sweep stopped taking it) put back
  // uninvited at the next restart instead. It is listed where it left from, and it comes back on a
  // press.
  it('is there for work that is only set aside, even though the tree is clean', async () => {
    await show([repo({ files: [], ahead: 0, set_aside: [aside()] })])
    expect(await screen.findByText(/1 change set aside/i)).toBeTruthy()
    expect(screen.getByRole('button', { name: /put back/i })).toBeTruthy()
  })

  it('puts it back by token, into the repository the row came from', async () => {
    ;(api.sourceControlPutBack as any).mockResolvedValue({ ok: true, restored: true })
    await show([repo({ files: [], ahead: 0, root: '/repo/web', set_aside: [aside()] })])
    fireEvent.click(await screen.findByRole('button', { name: /put back/i }))
    await waitFor(() => expect(api.sourceControlPutBack).toHaveBeenCalled())
    const [projectId, sent, token] = (api.sourceControlPutBack as any).mock.calls[0]
    expect(projectId).toBe('p1')
    expect(sent.root).toBe('/repo/web')
    // The token, never the `stash@{N}`: refs are positions, and one `git stash` between the poll
    // and the press renumbers every one of them.
    expect(token).toBe('aec6b12a')
  })

  // A pop that hits a conflicting file keeps the entry, and `run_command` drops the exit code — so
  // the server's words are the only thing that names where the work still is.
  it('keeps a refused put-back on screen, in the words that name the stash', async () => {
    ;(api.sourceControlPutBack as any).mockResolvedValue({
      ok: false, ref: 'stash@{0}',
      error: 'your uncommitted work could not be put back — it conflicts with the change in '
           + 'src/App.tsx. Nothing is lost: it is still in `git stash list` as stash@{0}.' })
    await show([repo({ files: [], ahead: 0, set_aside: [aside()] })])
    fireEvent.click(await screen.findByRole('button', { name: /put back/i }))
    const note = await screen.findByRole('status')
    expect(note.textContent).toContain('src/App.tsx')
    expect(note.textContent).toContain('stash@{0}')
  })

  it('keeps a refused push on screen rather than only flashing it', async () => {
    ;(api.sourceControlPush as any).mockResolvedValue({
      ok: false, error: "the push did not go through — 'master' is still 2 commit(s) ahead of origin/master." })
    await show([repo({ files: [], ahead: 2 })])
    fireEvent.click(await screen.findByRole('button', { name: /push 2/i }))
    const note = await screen.findByRole('status')
    expect(note.textContent).toContain('did not go through')
  })

  // --- the row reads as something you can act on ----------------------------------------------
  //
  // The product owner opened the bar and could not act on anything: "jeg ved ikke hvad jeg skal
  // bruge det til, for jeg kan ikke vælge noget". Every action already existed. What was missing was
  // any sign that the row was a control at all — the expander was a bare button styled as text,
  // separated from a label only by a hover colour, on a screen made of text.

  it('makes the whole row the control that opens it, not just the file count', async () => {
    await show([repo()])
    // The branch is on the far side of the row from the count. A name that spans both is the
    // assertion that the ROW is the button — the old one wrapped the four words "2 files changed".
    const row = await screen.findByRole('button', { name: /2 files changed on master/i })
    expect(row).toHaveAttribute('aria-expanded', 'false')
  })

  it('shows open and closed on the row itself, not only to a screen reader', async () => {
    await show([repo()])
    const row = await screen.findByRole('button', { name: /2 files changed/i })
    expect(row.textContent).toContain('▸')
    fireEvent.click(row)
    expect(row).toHaveAttribute('aria-expanded', 'true')
    expect(row.textContent).toContain('▾')
  })

  // --- every row opens, whatever is holding it open --------------------------------------------
  //
  // `changed === 0` used to render the headline as a <span>: a row that was there for commits to
  // push, or for set-aside work, had nothing to click at all.

  it('opens a row that is there for commits to push, and lists them', async () => {
    await show([repo({
      files: [], ahead: 2,
      commits: [{ sha: '9f2ab31', subject: 'fix(bar): the row expands' },
                { sha: '4c81d0e', subject: 'chore: bump deps' }],
    })])
    fireEvent.click(await screen.findByRole('button', { name: /2 commits to push/i }))
    expect(screen.getByText('fix(bar): the row expands')).toBeTruthy()
    expect(screen.getByText('4c81d0e')).toBeTruthy()
  })

  it('opens a row that is there only for set-aside work, and says the tree is clean', async () => {
    await show([repo({ files: [], ahead: 0, root: '/repo/web', set_aside: [aside()] })])
    fireEvent.click(await screen.findByRole('button', { name: /1 change set aside/i }))
    expect(screen.getByText(/nothing uncommitted/i)).toBeTruthy()
    // Which checkout this row is. A project of several repositories names the PART on the row, and
    // a part name is often '' — the path is the only thing that always answers it.
    expect(screen.getByText('/repo/web')).toBeTruthy()
  })

  // --- a branch that has never been pushed ------------------------------------------------------

  it('is there at all for a branch that has never been pushed', async () => {
    // The row's own absence was the first half of the defect: `ahead` is 0 without an upstream, so
    // a commit made from this bar onto a fresh branch left the bar entirely.
    const { container } = await show([neverPushed()])
    await screen.findByText(/1 commit to publish/i)
    expect(container).not.toBeEmptyDOMElement()
  })

  it('offers to publish a branch that has no upstream', async () => {
    await show([neverPushed()])
    const publish = await screen.findByRole('button', { name: /publish branch/i })
    // A different verb from Push, and it must not read as one: the person is choosing to put a
    // branch on a remote for the first time.
    expect(publish.textContent).not.toMatch(/^push/i)
    expect(screen.queryByRole('button', { name: /^push \d/i })).toBeNull()
  })

  it('publishes the row it was pressed on, and starts nothing else', async () => {
    ;(api.sourceControlPublish as any).mockResolvedValue({
      ok: true, branch: 'chore/secrets-out-of-source',
      upstream: 'origin/chore/secrets-out-of-source', remote: 'origin', published: 1 })
    const r = neverPushed({ root: '/repo/web' })
    await show([r])
    fireEvent.click(await screen.findByRole('button', { name: /publish branch/i }))
    await waitFor(() => expect(api.sourceControlPublish).toHaveBeenCalledWith('p1', r))
    // Publishing is the one action here that leaves the machine. Asserting on the whole client
    // surface, as the Commit test does, is what catches it going out through `sourceControlPush`
    // (which the server refuses without an upstream) or dragging a run along with it.
    const allowed = new Set(['sourceControl', 'sourceControlPublish'])
    for (const [name, fn] of Object.entries(api as Record<string, any>)) {
      if (allowed.has(name) || typeof fn !== 'function' || !fn.mock) continue
      expect.soft(fn, `${name} was called by pressing Publish`).not.toHaveBeenCalled()
    }
  })

  it('does not offer to publish where there is no remote to publish to', async () => {
    // The server refuses this, and would say so — but a button that is always refused is a button
    // that teaches people the bar does not work.
    await show([neverPushed({ remote: '', unpublished: 0, files: [{ code: 'M', path: 'a.ts' }] })])
    await screen.findByText(/1 file changed/i)
    // Deliberately looser than the positive lookups above: no button here may offer publishing
    // under ANY label, not just under the one this component happens to use today.
    expect(screen.queryByRole('button', { name: /publish/i })).toBeNull()
  })

  it('does not offer to publish a branch that already has an upstream', async () => {
    await show([repo({ files: [], ahead: 2, upstream: 'origin/master' })])
    await screen.findByRole('button', { name: /push 2/i })
    expect(screen.queryByRole('button', { name: /publish/i })).toBeNull()
  })

  it('keeps a refused publish on screen, in the words that say what to run', async () => {
    ;(api.sourceControlPublish as any).mockResolvedValue({
      ok: false,
      error: "'chore/secrets-out-of-source' was not published — it still has no upstream, so "
           + 'nothing of it reached origin. Run `git push -u origin chore/secrets-out-of-source` '
           + 'in a terminal to see what the remote said.' })
    await show([neverPushed()])
    fireEvent.click(await screen.findByRole('button', { name: /publish branch/i }))
    const note = await screen.findByRole('status')
    expect(note.textContent).toContain('git push -u origin chore/secrets-out-of-source')
  })

  // --- one status-bar item instead of a strip (redesign A2 Task 0) ------------------------------
  //
  // The person: "fjerne git nede i bunden — den fylder bare og er i vejen". The decisions stay
  // controls; they stop taking a row. The item is there on the same presence test as the strip was.

  it('is one compact item naming the branch and how much changed, closed until pressed', async () => {
    await show([repo()], { open: false })
    const item = await screen.findByRole('button', { name: /^source control/i })
    expect(item.textContent).toBe('⎇master·2 changed')
    expect(item).toHaveAttribute('aria-haspopup', 'dialog')
    expect(item).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('dialog', { name: 'Source control' })).toBeNull()
    fireEvent.click(item)
    expect(item).toHaveAttribute('aria-expanded', 'true')
    expect(popover()).toBeInTheDocument()
  })

  it('says what holds it open when nothing is uncommitted', async () => {
    await show([repo({ files: [], ahead: 0, set_aside: [aside()] })], { open: false })
    const item = await screen.findByRole('button', { name: /^source control/i })
    expect(item.textContent).toBe('⎇master·1 set aside')
  })

  it('counts every repository that has something waiting', async () => {
    await show([repo({ root: '/a' }), repo({ root: '/b', files: [{ code: 'M', path: 'x' }] }),
                repo({ root: '/c', files: [], ahead: 0 })], { open: false })
    const item = await screen.findByRole('button', { name: /^source control/i })
    expect(item.textContent).toBe('⎇2 repos·3 changed')
  })

  it('opens UPWARD out of the status bar, holding Commit, Set aside and Put back', async () => {
    await show([repo({ set_aside: [aside()] })])
    const pop = popover()
    expect(pop.className).toContain('bottom-full')
    fireEvent.click(within(pop).getByRole('button', { name: /2 files changed/i }))
    expect(within(pop).getByRole('button', { name: /commit to master/i })).toBeInTheDocument()
    expect(within(pop).getByRole('button', { name: /^set aside$/i })).toBeInTheDocument()
    expect(within(pop).getByRole('button', { name: /put back/i })).toBeInTheDocument()
  })

  it('closes on Escape and on a click elsewhere, as the context bill does', async () => {
    await show([repo()])
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: 'Source control' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /^source control/i }))
    fireEvent.mouseDown(document.body)
    expect(screen.queryByRole('dialog', { name: 'Source control' })).toBeNull()
  })

  // Final review M13: it takes focus when it opens, so it gives it back when it closes.
  it('gives the keyboard back to the item on Escape, and leaves it where a click put it', async () => {
    await show([repo()])
    const item = screen.getByRole('button', { name: /^source control/i })
    expect(document.activeElement).toBe(popover())
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(document.activeElement).toBe(item)
    fireEvent.click(item)
    const elsewhere = document.body.appendChild(document.createElement('button'))
    elsewhere.focus()
    fireEvent.mouseDown(elsewhere)
    expect(screen.queryByRole('dialog', { name: 'Source control' })).toBeNull()
    expect(document.activeElement).toBe(elsewhere)
    elsewhere.remove()
  })

  // Same rule as the bill (StatusBar.test.tsx): jsdom computes no layout, so the assertion is on the
  // class lists — nothing between the popover and the item's own wrapper may clip.
  it('is never clipped by what it sits in', async () => {
    const CLIPS = /(?:^|:)(?:overflow(?:-[xy])?-(?!visible$)[a-z]+|truncate|text-ellipsis|contain-[a-z]+)$/
    const { container } = await show([repo()])
    for (let el = popover().parentElement; el && el !== container; el = el.parentElement) {
      expect({ tag: el.tagName, clips: el.className.split(/\s+/).filter((c) => CLIPS.test(c)) })
        .toEqual({ tag: el.tagName, clips: [] })
    }
  })

  // ⌘K opens it too, and the person who reached it from the keyboard must not have to Tab across the
  // whole screen to get into it.
  it('takes the keyboard when it opens', async () => {
    await show([repo()])
    expect(popover()).toHaveFocus()
  })

  it('opens from outside with the named repository already expanded', async () => {
    await show([repo({ root: '/repo/web' })], { open: false })
    await screen.findByRole('button', { name: /^source control/i })
    act(() => useSourceControl.getState().show('/repo/web'))
    expect(within(popover()).getByRole('button', { name: /commit to master/i })).toBeInTheDocument()
  })
})

// ⌘K reaches what the item holds (a control that leaves the screen stays reachable).
describe('sourceControlActions', () => {
  const base = (over: Partial<SourceControlRepo> = {}): SourceControlRepo => ({
    part: '', root: '/repo', branch: 'master', detached: false, upstream: 'origin/master',
    ahead: 0, remote: 'origin', unpublished: 0, commits: [],
    files: [{ code: 'M', path: 'src/App.tsx' }], message: 'chore: update', ...over,
  })
  const labels = (repos: SourceControlRepo[]) => sourceControlActions(repos).map((a) => a.label)

  beforeEach(() => useSourceControl.setState({ repos: [], open: false, openRoot: '' }))

  it('offers nothing when no repository has anything waiting', () => {
    expect(labels([base({ files: [] })])).toEqual([])
  })

  it('offers Commit and Set aside for uncommitted changes', () => {
    expect(labels([base()])).toEqual(['Commit changes…', 'Set aside changes…'])
  })

  it('does not offer to commit onto a detached HEAD', () => {
    expect(labels([base({ detached: true, branch: '' })])).toEqual(['Set aside changes…'])
  })

  it('offers Put back once per set-aside entry', () => {
    const r = base({ files: [], set_aside: [
      { token: 't1', ref: 'stash@{0}', message: 'a' }, { token: 't2', ref: 'stash@{1}', message: 'b' }] })
    expect(labels([r])).toEqual(['Put back stash@{0}…', 'Put back stash@{1}…'])
  })

  it('names the repository when more than one has something waiting', () => {
    expect(labels([base({ part: 'web', root: '/p/web' }), base({ part: '', root: '/p/api' })])).toEqual([
      'Commit changes in web…', 'Set aside changes in web…',
      'Commit changes in /p/api…', 'Set aside changes in /p/api…',
    ])
  })

  it('opens the popover on the repository it names, and never acts by itself', () => {
    const [commit] = sourceControlActions([base({ root: '/repo/web' })])
    commit.run()
    expect(useSourceControl.getState()).toMatchObject({ open: true, openRoot: '/repo/web' })
    expect(api.sourceControlCommit).not.toHaveBeenCalled()
  })

  it('gives every entry a distinct id', () => {
    const ids = sourceControlActions([base({ root: '/a', set_aside: [{ token: 't', ref: 's', message: '' }] }),
                                      base({ root: '/b' })]).map((a) => a.id)
    expect(new Set(ids).size).toBe(ids.length)
  })
})

// Final review M16: when only a note holds the item open, the item says so — and says "error" for a
// refused action — instead of a bare ⎇ that hides it.
describe('the item with only a note', () => {
  it('names the note, and an error as an error', async () => {
    const { summary } = await import('./SourceControlBar')
    expect(summary([], { tone: 'error' })).toEqual({ where: '', what: 'error' })
    expect(summary([], { tone: 'success' })).toEqual({ where: '', what: 'note' })
    expect(summary([], null)).toEqual({ where: '', what: '' })
  })
})
