// @vitest-environment jsdom
// The Changes tab (26/9): the person had to open another program to see what "5 files changed" were.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ChangesPanel } from './ChangesPanel'
import { SessionTabs } from './SessionTabs'
import { api, type SourceControlRepo } from '../lib/api'
import { useSourceControl } from '../store/sourceControl'
import { useConfirm } from '../store/confirm'
import { act } from '@testing-library/react'

const REPO: SourceControlRepo = {
  part: 'api', root: '/p/api', branch: 'master', detached: false, upstream: 'origin/master', ahead: 0,
  files: [{ code: ' M', path: 'app/User.php' }, { code: '??', path: 'notes.md' }],
  message: 'chore: update 2 files', set_aside: [],
} as SourceControlRepo

beforeEach(() => {
  useSourceControl.setState({ repos: [REPO], open: false, openRoot: '', reviewAt: 0 })
  vi.spyOn(api, 'sourceControl').mockResolvedValue({ ok: true, repos: [REPO] })
  vi.spyOn(api, 'sourceControlDiff').mockImplementation(async (_p, _r, path) => ({
    ok: true, path, code: ' M', binary: false, truncated: false,
    diff: `--- a/${path}\n+++ b/${path}\n@@ -1 +1 @@\n-old line\n+new line\n`,
  }))
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('the Changes tab', () => {
  it('lists the files and opens on the first one’s change, added and removed lines coloured', async () => {
    render(<ChangesPanel projectId="p1" />)
    expect(screen.getByRole('button', { name: 'app/User.php' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'notes.md' })).toBeTruthy()
    await waitFor(() => expect(screen.getByText('new line')).toBeTruthy())
    // the WHOLE file is asked for, so the change is shown in place, as an editor shows it
    expect(api.sourceControlDiff).toHaveBeenCalledWith('p1', '/p/api', 'app/User.php', true)
    expect((screen.getByText('new line') as HTMLElement).style.background).toContain('var(--success)')
    expect((screen.getByText('old line') as HTMLElement).style.background).toContain('var(--danger)')
  })

  it('shows another file’s change when it is picked', async () => {
    render(<ChangesPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: 'notes.md' }))
    await waitFor(() => expect(api.sourceControlDiff).toHaveBeenCalledWith('p1', '/p/api', 'notes.md', true))
  })

  it('commits only the ticked files, under the message shown', async () => {
    const commit = vi.spyOn(api, 'sourceControlCommit').mockResolvedValue({ ok: true, branch: 'master', committed: ['app/User.php'] })
    render(<ChangesPanel projectId="p1" />)
    fireEvent.click(screen.getByLabelText('Include notes.md'))
    fireEvent.click(screen.getByRole('button', { name: 'Commit 1 to master' }))
    await waitFor(() => expect(commit).toHaveBeenCalledWith('p1', REPO, 'chore: update 2 files', ['app/User.php']))
  })

  it('writes the message from the change only when asked', async () => {
    const suggest = vi.spyOn(api, 'sourceControlSuggest').mockResolvedValue({ ok: true, message: 'fix(user): rename field' })
    render(<ChangesPanel projectId="p1" />)
    expect(suggest).not.toHaveBeenCalled()                       // opening costs no model call
    fireEvent.click(screen.getByRole('button', { name: 'Suggest message' }))
    await waitFor(() => expect((screen.getByLabelText('Commit message') as HTMLTextAreaElement).value)
      .toBe('fix(user): rename field'))
    expect(suggest).toHaveBeenCalledWith('p1', '/p/api', ['app/User.php', 'notes.md'])
  })

  it('discards a file only after asking, and says how to get it back', async () => {
    const discard = vi.spyOn(api, 'sourceControlDiscard').mockResolvedValue({ ok: true, discarded: ['notes.md'] })
    render(<ChangesPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Discard notes.md' }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    expect(useConfirm.getState().opts?.body).toMatch(/Put back/)
    expect(discard).not.toHaveBeenCalled()
    await act(async () => useConfirm.getState().respond(true))
    await waitFor(() => expect(discard).toHaveBeenCalledWith('p1', '/p/api', ['notes.md']))
  })

  it('discards nothing when the question is answered no', async () => {
    const discard = vi.spyOn(api, 'sourceControlDiscard').mockResolvedValue({ ok: true })
    render(<ChangesPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Discard 2' }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    await act(async () => useConfirm.getState().respond(false))
    expect(discard).not.toHaveBeenCalled()
  })

  it('lists what was discarded where it was discarded, and puts it back', async () => {
    const after = { ...REPO, set_aside: [{ token: 't1', ref: 'stash@{0}', message: 'm', discarded: 'app/User.php' },
                                         { token: 't2', ref: 'stash@{1}', message: 'm', discarded: '' }] }
    useSourceControl.setState({ repos: [after] })
    vi.spyOn(api, 'sourceControl').mockResolvedValue({ ok: true, repos: [after] })
    const back = vi.spyOn(api, 'sourceControlPutBack').mockResolvedValue({ ok: true, restored: true })
    render(<ChangesPanel projectId="p1" />)
    const list = await screen.findByRole('list', { name: 'Discarded' })
    expect(list.textContent).toContain('app/User.php')
    expect(list.querySelectorAll('li').length).toBe(1)          // a plain Set aside is the bar's, not this
    fireEvent.click(screen.getByRole('button', { name: /Put back/ }))
    await waitFor(() => expect(back).toHaveBeenCalledWith('p1', after, 't1'))
  })

  it('says so when there is nothing to commit, and offers no Discard anywhere', async () => {
    const clean = { ...REPO, files: [], ahead: 0 }
    useSourceControl.setState({ repos: [clean] })
    vi.spyOn(api, 'sourceControl').mockResolvedValue({ ok: true, repos: [clean] })
    render(<ChangesPanel projectId="p1" />)
    expect(screen.getByText(/working tree is clean/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /discard/i })).toBeNull()
  })
})

describe('the tab itself', () => {
  it('sits beside Chat and Plan and counts what is waiting', () => {
    render(<SessionTabs active="chat" onSelect={() => {}} />)
    expect(screen.getByRole('button', { name: /Changes · 2/ })).toBeTruthy()
  })

  it('opens from the status bar’s Review changes', () => {
    useSourceControl.getState().review()
    expect(useSourceControl.getState().reviewAt).toBeGreaterThan(0)
    expect(useSourceControl.getState().open).toBe(false)
  })
})

describe('when a change cannot be shown', () => {
  it('says so, instead of asking to pick the file already picked', async () => {
    vi.spyOn(api, 'sourceControlDiff').mockResolvedValue({ ok: false, error: 'that file has no uncommitted change (any more)' })
    render(<ChangesPanel projectId="p1" />)
    await waitFor(() => expect(screen.getByText(/Could not show this file's change: that file has no/)).toBeTruthy())
    expect(screen.queryByText(/Pick a file/)).toBeNull()
  })
})

// Merging into the default branch (9/10): moved here from a conversation card that read "The fix is
// on beta" with a Deliver button nobody understood — and showed up in a brand-new empty session.
describe('merging a branch into the default branch', () => {
  const CLEAN: SourceControlRepo = { ...REPO, branch: 'feature', upstream: '', files: [], message: '' }
  const withOffer = (merge: SourceControlRepo['merge']): SourceControlRepo => ({ ...CLEAN, merge })
  const show = (repo: SourceControlRepo) => {
    useSourceControl.setState({ repos: [repo] })
    vi.spyOn(api, 'sourceControl').mockResolvedValue({ ok: true, repos: [repo] })
  }

  it('says how many commits are not in the default yet, and the button says it goes via GitHub', async () => {
    show(withOffer({ branch: 'feature', sha: 'abc123', default_branch: 'main', ahead: 2, route: 'github', allowed: true, reason: '' }))
    render(<ChangesPanel projectId="p1" />)
    expect(screen.getByText(/has 2 commits that aren't in/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Merge into main (via a pull request on GitHub)' })).toBeTruthy()
  })

  it('a local repository merges locally, after a confirmation naming the branch, the default and the route', async () => {
    show(withOffer({ branch: 'feature', sha: 'abc123', default_branch: 'master', ahead: 1, route: 'local', allowed: true, reason: '' }))
    const merge = vi.spyOn(api, 'sourceControlMerge').mockResolvedValue({ ok: true, route: 'local' })
    render(<ChangesPanel projectId="p1" />)
    expect(screen.getByText(/has 1 commit that isn't in/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Merge into master' }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    const opts = useConfirm.getState().opts!
    expect(`${opts.title} ${opts.body}`).toMatch(/feature/)
    expect(`${opts.title} ${opts.body}`).toMatch(/master/)
    expect(opts.body).toMatch(/on this machine/)
    await act(async () => useConfirm.getState().respond(true))
    await waitFor(() => expect(merge).toHaveBeenCalledWith('p1', '/p/api', 'feature', 'abc123'))
    await waitFor(() => expect(api.sourceControl).toHaveBeenCalledTimes(2))   // refreshed after
  })

  it('a note after a merge is a warning, not an error', async () => {
    show(withOffer({ branch: 'feature', sha: 'abc123', default_branch: 'main', ahead: 1, route: 'github', allowed: true, reason: '' }))
    vi.spyOn(api, 'sourceControlMerge').mockResolvedValue({ ok: true, route: 'github', pr_url: 'https://gh/pr/7', note: 'merged as a squash — …' })
    const { useToasts } = await import('../store/toasts')
    const pushed = vi.spyOn(useToasts.getState(), 'push')
    render(<ChangesPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Merge into main (via a pull request on GitHub)' }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    await act(async () => useConfirm.getState().respond(true))
    await waitFor(() => expect(pushed).toHaveBeenCalledWith('merged as a squash — …', 'warning'))
  })

  it("the confirmation says when Glyph's own branch is force-updated on GitHub", async () => {
    show(withOffer({ branch: 'improve/fix-1', sha: 'abc123', default_branch: 'beta', ahead: 1, route: 'github', allowed: true, reason: '', own_branch: true }))
    render(<ChangesPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Merge into beta (via a pull request on GitHub)' }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    expect(useConfirm.getState().opts?.body).toMatch(/Glyph's own branch — its remote copy is updated to match/)
    await act(async () => useConfirm.getState().respond(false))
  })

  it('declining the confirmation merges nothing', async () => {
    show(withOffer({ branch: 'feature', sha: 'abc123', default_branch: 'master', ahead: 1, route: 'local', allowed: true, reason: '' }))
    const merge = vi.spyOn(api, 'sourceControlMerge').mockResolvedValue({ ok: true })
    render(<ChangesPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Merge into master' }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    await act(async () => useConfirm.getState().respond(false))
    expect(merge).not.toHaveBeenCalled()
  })

  it('a merge that is not allowed says why, and its button is disabled', async () => {
    const reason = "master has moved on since feature branched off — the two must be combined first; ask Glyph in a conversation to merge them."
    show(withOffer({ branch: 'feature', sha: 'abc123', default_branch: 'master', ahead: 1, route: 'local', allowed: false, reason }))
    render(<ChangesPanel projectId="p1" />)
    expect(screen.getByText(reason)).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Merge into master' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('no line when there is no offer (default branch or the project’s work line)', async () => {
    show({ ...REPO, merge: null })
    render(<ChangesPanel projectId="p1" />)
    expect(screen.queryByText(/that aren't in|that isn't in/)).toBeNull()
    expect(screen.queryByRole('button', { name: /Merge into/ })).toBeNull()
  })
})
