// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { GithubRepo } from '../lib/api'

const REPO: GithubRepo = { slug: 'octo__hello', url: 'https://github.com/octo/hello',
  local_path: '/ws/repos/octo__hello', default_branch: 'main', autonomy_level: 'propose',
  project_id: null, added_at: '', last_synced_at: null }

type Conn = { owner: string; kind: 'app' | 'token'; state: string; bot_login: string | null; slug?: string;
  repos?: number | null; install_url?: string; manage_url?: string }
const store = { repos: [REPO] as GithubRepo[],
  status: { configured: true, bot_login: 'glyph-bot', gh_available: true, connections: [] as Conn[],
            repos: {} as Record<string, 'app' | 'token' | 'none'> },
  connectApp: vi.fn(), disconnectApp: vi.fn(), connectManual: vi.fn(),
  issues: {} as Record<string, { number: number; title: string }[]>,
  pulls: {} as Record<string, { number: number; title: string }[]>,
  load: vi.fn(), loadStatus: vi.fn(), add: vi.fn(), remove: vi.fn(), setAutonomy: vi.fn(), sync: vi.fn(),
  setToken: vi.fn(), loadIssues: vi.fn(),
  issueAction: vi.fn(async () => ({ session_id: 's1', project_id: 'p1' })),
  loadPulls: vi.fn(),
  prAction: vi.fn(async () => ({ session_id: 's2', project_id: 'p1' })),
  review: vi.fn(async () => ({ session_id: 's3', project_id: 'p1' })) }
const mockOpen = vi.fn()

vi.mock('../store/repos', () => ({ useRepos: (sel?: (s: typeof store) => unknown) => (sel ? sel(store) : store) }))
const projectsLoad = vi.fn(async () => {})
const projectsList: { id: string; name: string }[] = []
vi.mock('../store/projects', () => ({ useProjects: { getState: () => ({ load: projectsLoad, projects: projectsList }) } }))
const confirmChoice = vi.fn(async () => ({ ok: true, checked: false }))
vi.mock('../store/confirm', () => ({ confirmChoice: (...a: unknown[]) => confirmChoice(...(a as [])) }))
vi.mock('../store/toasts', () => ({ useToasts: (sel?: (s: { push: typeof vi.fn }) => unknown) => { const s = { push: vi.fn() }; return sel ? sel(s) : s } }))

import { ReposPanel, issueState } from './ReposPanel'

const run = (over: Record<string, unknown> = {}) => ({
  session_id: 's1', project_id: 'gh', status: 'running', action: 'fix', pr: null, ...over,
})

beforeEach(() => {
  vi.clearAllMocks(); store.repos = [REPO]; store.issues = {}; store.pulls = {}
  store.status = { ...store.status, connections: [], repos: {} }
})

// Redesign A2 Task 5: a review, a sync and removing the repo moved off the row into its RowMenu.
const fromRepoMenu = (item: string | RegExp) => {
  fireEvent.click(screen.getByRole('button', { name: 'Repo actions' }))
  fireEvent.click(screen.getByRole('menuitem', { name: item }))
}

describe('ReposPanel', () => {
  it('renders a repo row with its slug', () => {
    render(<ReposPanel />)
    expect(screen.getByText('octo__hello')).toBeTruthy()
  })
  it('clicking an autonomy pill calls setAutonomy', () => {
    render(<ReposPanel />)
    fireEvent.click(screen.getByTitle('Auto'))
    expect(store.setAutonomy).toHaveBeenCalledWith('octo__hello', 'auto')
  })
  it('Repos › Repo actions › remove', async () => {
    // delete confirms then removes, keeping what Glyph learned by default
    render(<ReposPanel />)
    fromRepoMenu('Remove repo')
    await waitFor(() => expect(store.remove).toHaveBeenCalledWith('octo__hello', false))
  })
  it('delete purges the learned state when the box is ticked', async () => {
    confirmChoice.mockResolvedValueOnce({ ok: true, checked: true })
    render(<ReposPanel />)
    fromRepoMenu('Remove repo')
    await waitFor(() => expect(store.remove).toHaveBeenCalledWith('octo__hello', true))
  })
  it('delete does nothing when cancelled', async () => {
    confirmChoice.mockResolvedValueOnce({ ok: false, checked: false })
    render(<ReposPanel />)
    fromRepoMenu('Remove repo')
    // wait for the dialog promise to actually settle first — asserting "not called" immediately
    // would pass even if cancelling DID remove, since remove() is only reached after the await.
    await waitFor(() => expect(confirmChoice).toHaveBeenCalled())
    await Promise.resolve()
    expect(store.remove).not.toHaveBeenCalled()
  })
  it('Repos › Repo actions › sync', async () => {
    store.sync.mockResolvedValueOnce({ ok: true, pushed: true, branch: 'main' } as never)
    render(<ReposPanel />)
    fromRepoMenu('Sync')
    await waitFor(() => expect(store.sync).toHaveBeenCalledWith('octo__hello'))
  })
  it('keeps Issues and PRs — the row’s own lists — as buttons', () => {
    render(<ReposPanel />)
    expect(screen.getByRole('button', { name: /Issues/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /PRs/ })).toBeTruthy()
  })
  it('empty state when no repos', () => {
    store.repos = []
    render(<ReposPanel />)
    expect(screen.getByText(/No repos/i)).toBeTruthy()
  })
  it('Fix dispatches an action and opens the new session', async () => {
    store.issues = { octo__hello: [{ number: 4, title: 'a bug' }] }
    render(<ReposPanel onOpenSession={mockOpen} />)
    expect(screen.getByText(/#4/)).toBeTruthy()
    fireEvent.click(screen.getByTitle('Fix #4'))
    expect(store.issueAction).toHaveBeenCalledWith('octo__hello', 4, 'fix')
    await waitFor(() => expect(mockOpen).toHaveBeenCalledWith('p1', 's1'))
  })
  it('PR Review dispatches and opens the new session', async () => {
    store.pulls = { octo__hello: [{ number: 7, title: 'a feature' }] }
    render(<ReposPanel onOpenSession={mockOpen} />)
    fireEvent.click(screen.getByTitle('Review PR #7'))
    expect(store.prAction).toHaveBeenCalledWith('octo__hello', 7, 'review')
    await waitFor(() => expect(mockOpen).toHaveBeenCalledWith('p1', 's2'))
  })
  it('Repos › Repo actions › review', async () => {
    // dispatches a codebase review and opens the session
    render(<ReposPanel onOpenSession={mockOpen} />)
    fromRepoMenu('Review the codebase')
    expect(store.review).toHaveBeenCalledWith('octo__hello')
    await waitFor(() => expect(mockOpen).toHaveBeenCalledWith('p1', 's3'))
  })
  it('reloads the project list before opening (a new repo project may have been created)', async () => {
    render(<ReposPanel onOpenSession={mockOpen} />)
    fromRepoMenu('Review the codebase')
    await waitFor(() => expect(projectsLoad).toHaveBeenCalled())
    await waitFor(() => expect(mockOpen).toHaveBeenCalledWith('p1', 's3'))
  })

  it('an in-progress issue shows Running + Open instead of the action pills', () => {
    store.issues = { octo__hello: [{ number: 4, title: 'a bug', glyph: run() }] as never }
    render(<ReposPanel onOpenSession={mockOpen} />)
    expect(screen.getByText(/Running/)).toBeTruthy()
    expect(screen.queryByTitle('Fix #4')).toBeNull()  // no dispatch pills while it runs
    expect(screen.getByText('In progress · 1')).toBeTruthy()
  })

  it('a fixed issue shows the PR link and opens its session', async () => {
    store.issues = { octo__hello: [{ number: 4, title: 'a bug',
      glyph: run({ status: 'done', pr: { number: 123, url: 'https://github.com/octo/hello/pull/123' } }) }] as never }
    render(<ReposPanel onOpenSession={mockOpen} />)
    const link = screen.getByText(/PR #123/) as HTMLAnchorElement
    expect(link.closest('a')?.getAttribute('href')).toBe('https://github.com/octo/hello/pull/123')
    fireEvent.click(screen.getByTitle('Open the session'))
    await waitFor(() => expect(mockOpen).toHaveBeenCalledWith('gh', 's1'))
  })

  it('a failed issue shows Failed and a Retry pill', () => {
    store.issues = { octo__hello: [{ number: 4, title: 'a bug', glyph: run({ status: 'error' }) }] as never }
    render(<ReposPanel onOpenSession={mockOpen} />)
    expect(screen.getByText('Failed')).toBeTruthy()
    expect(screen.getByTitle('Retry fix #4')).toBeTruthy()
  })
})

describe('issueState', () => {
  it('maps a run to the right board state', () => {
    expect(issueState(null)).toBe('todo')
    expect(issueState(undefined)).toBe('todo')
    expect(issueState(run({ status: 'queued' }) as never)).toBe('progress')
    expect(issueState(run({ status: 'running' }) as never)).toBe('progress')
    expect(issueState(run({ status: 'done', pr: { number: 1, url: 'u' } }) as never)).toBe('done')
    expect(issueState(run({ status: 'error' }) as never)).toBe('failed')
    expect(issueState(run({ status: 'done', pr: null }) as never)).toBe('done_nopr')
  })
})


describe('ReposPanel — the issue desk', () => {
  it("a repository shows its autopilot and links to the project's Parts", () => {
    projectsList.splice(0, projectsList.length, { id: 'p1', name: 'Acme' })
    store.repos = [{ ...REPO, desk_mode: 'investigate', desk_branch: 'beta', desk_project_id: 'p1' }]
    const open = vi.fn()
    render(<ReposPanel onOpenProject={open} />)
    expect(screen.getByText('Issue desk: Investigate on beta · Acme')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Open Parts' }))
    expect(open).toHaveBeenCalledWith('p1')
  })

  it('shows Fix issues, and Autopilot when Glyph also finds its own bugs', () => {
    store.repos = [{ ...REPO, desk_mode: 'fix', desk_branch: 'beta', desk_project_id: 'p1' }]
    projectsList.splice(0, projectsList.length, { id: 'p1', name: 'Acme' })
    const { unmount } = render(<ReposPanel />)
    expect(screen.getByText('Issue desk: Fix issues on beta · Acme')).toBeInTheDocument()
    unmount()
    store.repos = [{ ...REPO, desk_mode: 'fix', desk_hunt: 1, desk_branch: 'beta', desk_project_id: 'p1' }]
    render(<ReposPanel />)
    expect(screen.getByText('Issue desk: Autopilot on beta · Acme')).toBeInTheDocument()
  })

  it('shows Fix (PRs only) when it works on the default branch', () => {
    store.repos = [{ ...REPO, desk_mode: 'fix', desk_branch: REPO.default_branch, desk_project_id: 'p1' }]
    projectsList.splice(0, projectsList.length, { id: 'p1', name: 'Acme' })
    render(<ReposPanel />)
    expect(screen.getByText(`Issue desk: Fix issues (PRs only) on ${REPO.default_branch} · Acme`)).toBeInTheDocument()
  })

  it('a repository the desk does not watch says Off', () => {
    store.repos = [{ ...REPO, desk_mode: 'off' }]
    render(<ReposPanel />)
    expect(screen.getByText('Issue desk: Off')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Open Parts' })).toBeNull()
  })
})


describe('ReposPanel — connecting GitHub', () => {
  it('a rejected token is not shown as connected', () => {
    store.status = { ...store.status, configured: false, bot_login: 'glyphy-bot',
      connections: [{ owner: '', kind: 'token', state: 'rejected', bot_login: null }] }
    render(<ReposPanel />)
    expect(screen.getByText('Personal access token — GitHub refused it (401). Paste a new one.')).toBeInTheDocument()
    expect(screen.queryByText('@glyphy-bot')).toBeNull()
  })

  it('an app connection shows its bot and repo count', () => {
    store.status = { ...store.status, connections: [{ owner: 'ExampleOrg', kind: 'app', state: 'ok',
      bot_login: 'glyph-example[bot]', slug: 'glyph-example', repos: 20,
      install_url: 'https://github.com/apps/glyph-example/installations/new',
      manage_url: 'https://github.com/organizations/ExampleOrg/settings/apps/glyph-example' }] }
    render(<ReposPanel />)
    expect(screen.getByText('ExampleOrg — Connected as glyph-example[bot] · 20 repositories')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Manage on GitHub' }).getAttribute('href'))
      .toBe('https://github.com/organizations/ExampleOrg/settings/apps/glyph-example')
  })

  it('a not-installed app links to installing it', () => {
    store.status = { ...store.status, connections: [{ owner: 'ExampleOrg', kind: 'app', state: 'not_installed',
      bot_login: 'x[bot]', slug: 'x', repos: null, install_url: 'https://github.com/apps/x/installations/new', manage_url: '' }] }
    render(<ReposPanel />)
    expect(screen.getByText('ExampleOrg — Not installed.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Install' }).getAttribute('href')).toBe('https://github.com/apps/x/installations/new')
  })

  it('Connect posts the manifest to GitHub', async () => {
    const submitted: HTMLFormElement[] = []
    const orig = HTMLFormElement.prototype.submit
    HTMLFormElement.prototype.submit = function (this: HTMLFormElement) { submitted.push(this) }
    store.connectApp.mockResolvedValueOnce({ ok: true, action: 'https://github.com/organizations/octo/settings/apps/new?state=s1',
      manifest: { name: 'Glyph octo' } })
    try {
      render(<ReposPanel />)
      fireEvent.click(screen.getByRole('button', { name: 'Connect GitHub…' }))
      fireEvent.change(screen.getByLabelText('Organisation or account'), { target: { value: 'octo' } })
      fireEvent.click(screen.getByRole('button', { name: 'Continue on GitHub' }))
      await waitFor(() => expect(submitted).toHaveLength(1))
      expect(store.connectApp).toHaveBeenCalledWith('octo', window.location.origin)
      const form = submitted[0]
      expect(form.method.toLowerCase()).toBe('post')
      expect(form.action).toBe('https://github.com/organizations/octo/settings/apps/new?state=s1')
      const input = form.querySelector('input[name="manifest"]') as HTMLInputElement
      expect(JSON.parse(input.value)).toEqual({ name: 'Glyph octo' })
    } finally { HTMLFormElement.prototype.submit = orig }
  })

  it('suggests the owners of the repos Glyph knows', () => {
    render(<ReposPanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Connect GitHub…' }))
    expect((screen.getByLabelText('Organisation or account') as HTMLInputElement).value).toBe('octo')
  })

  it('each repo row says how Glyph reaches it', () => {
    store.status = { ...store.status, repos: { octo__hello: 'none' } }
    render(<ReposPanel />)
    expect(screen.getByText('no access')).toBeInTheDocument()
  })

  it('a repo outside the app links to installing the app on its owner', () => {
    store.status = { ...store.status, repos: { octo__hello: 'none' }, connections: [{ owner: 'Octo', kind: 'app',
      state: 'ok', bot_login: 'g[bot]', slug: 'g', repos: 3, install_url: 'https://github.com/apps/g/installations/new', manage_url: '' }] }
    render(<ReposPanel />)
    expect(screen.getByRole('link', { name: 'Install the app on Octo' }).getAttribute('href'))
      .toBe('https://github.com/apps/g/installations/new')
  })

  it('Disconnect asks, then forgets the app', async () => {
    store.status = { ...store.status, connections: [{ owner: 'ExampleOrg', kind: 'app', state: 'ok',
      bot_login: 'b[bot]', slug: 'b', repos: 1, install_url: '', manage_url: 'https://github.com/x' }] }
    store.disconnectApp.mockResolvedValueOnce({ ok: true, manage_url: 'https://github.com/x' })
    render(<ReposPanel />)
    fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(store.disconnectApp).toHaveBeenCalledWith('ExampleOrg'))
    expect(confirmChoice).toHaveBeenCalled()
  })
})
