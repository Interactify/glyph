import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { DeskStatus, stateWords } from './DeskStatus'
import { api, type DeskRepoView, type DeskView } from '../lib/api'
vi.mock('../lib/api')

const repo = (over: Partial<DeskRepoView> = {}): DeskRepoView => ({
  slug: 'example__acme-api', mode: 'fix', scope: 'all', branch: 'beta',
  checked_at: Date.now() / 1000 - 60, ok: true, error: '', seen: 0,
  issues: [], skipped: [], ...over,
})
const view = (repos: DeskRepoView[], over: Partial<DeskView> = {}): DeskView =>
  ({ ok: true, poll_seconds: 300, error: null, repos, ...over })

describe('DeskStatus — what the issue desk saw and does', () => {
  beforeEach(() => { vi.resetAllMocks() })

  it('shows nothing when no repository of the project is on the desk', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([]))
    const { container } = render(<DeskStatus projectId="p1" />)
    await waitFor(() => expect(api.getDesk).toHaveBeenCalledWith('p1'))
    await new Promise((r) => setTimeout(r, 0))
    expect(container.textContent).toBe('')
  })

  it('names the repository, its mode and branch, and when it last read GitHub', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo()]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/acme-api · Fix issues → beta/)).toBeInTheDocument()
    const d = new Date(Date.now() - 60_000)
    const hhmm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
    expect(screen.getByText(new RegExp(`checked ${hhmm}`))).toBeInTheDocument()
  })

  it('a repository not read yet says so — never a check mark', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ checked_at: null, ok: null })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/not checked yet/)).toBeInTheDocument()
    expect(screen.queryByText(/checked \d/)).toBeNull()
    expect(screen.queryByText(/No open issues/)).toBeNull()
  })

  it('a failed read shows what GitHub answered', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ ok: false, error: 'HTTP 401: Bad credentials' })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/HTTP 401: Bad credentials/)).toBeInTheDocument()
    expect(screen.queryByText(/No open issues/)).toBeNull()
  })

  it('an issue with a session opens it; every issue links to GitHub', async () => {
    const open = vi.fn()
    ;(api.getDesk as any).mockResolvedValue(view([repo({ issues: [
      { number: 1, title: 'Review link has no route', state: 'investigating', since: null, session_id: 's1',
        pr_number: 0, reason: '', url: 'https://github.com/o/api/issues/1' },
      { number: 5, title: 'Later', state: 'queued', since: null, session_id: '', pr_number: 0, reason: '',
        url: 'https://github.com/o/api/issues/5' },
    ] })]))
    render(<DeskStatus projectId="p1" onOpenSession={open} />)
    fireEvent.click(await screen.findByRole('button', { name: /#1 Review link has no route/ }))
    expect(open).toHaveBeenCalledWith('p1', 's1')
    expect(screen.queryByRole('button', { name: /#5 Later/ })).toBeNull()
    expect(screen.getByRole('img', { name: 'queued' })).toBeInTheDocument()      // #5 waits its turn — not "stopped"
    const links = screen.getAllByRole('link', { name: /on GitHub/ })
    expect(links.map((a) => a.getAttribute('href'))).toEqual(
      ['https://github.com/o/api/issues/1', 'https://github.com/o/api/issues/5'])
  })

  it('a skipped issue says why', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ skipped: [
      { number: 9, title: 'From a stranger', reason: 'the author has no write access', url: 'u' }] })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/skipped: the author has no write access/)).toBeInTheDocument()
  })

  it('a repository that also finds its own bugs is named Autopilot', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ hunt: true })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/acme-api · Autopilot → beta/)).toBeInTheDocument()
  })

  it('says the states in words; on Fix issues an answer goes straight on to the fix', () => {
    expect(stateWords('no-change', 'fix')).toBe('nothing should change — comment on GitHub to send it back')
    expect(stateWords('answered', 'fix')).toBe('answered — the fix is next')
    expect(stateWords('answered', 'investigate')).toBe('answered — reply on GitHub to continue')
    expect(stateWords('something-new', 'fix')).toBe('something-new')
  })
})

describe('DeskStatus — never live-looking over stale data', () => {
  beforeEach(() => { vi.resetAllMocks() })

  it('a read that worked with nothing to do says so', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ checked_at: Date.now() / 1000 })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/No open issues for Glyph — it looks again every 5 min/)).toBeInTheDocument()
  })

  it('a pass from long ago is a warning, not "checked"', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ checked_at: Date.now() / 1000 - 6 * 3600 })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/last checked .* — not since/)).toBeInTheDocument()
  })

  it('another project never shows the last project\'s desk', async () => {
    ;(api.getDesk as any).mockResolvedValueOnce(view([repo()])).mockReturnValueOnce(new Promise(() => {}))
    const { rerender, container } = render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/acme-api/)).toBeInTheDocument()
    rerender(<DeskStatus projectId="p2" />)
    await waitFor(() => expect(container.textContent).toBe(''))
  })

  it('says which containers were not running and where to allow starting them — the issue never does', async () => {
    const app = { at: Date.now() / 1000 - 60, url: '', why: 'acme-api/dev: vite: command not found',
                  containers_down: ['acme-api/webserver'] }
    ;(api.getDesk as any).mockResolvedValue(view([repo({ app })]))
    const { unmount } = render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/Containers not running in the last run: webserver/)).toBeInTheDocument()
    expect(screen.getByText(/allow the desk to start them/)).toBeInTheDocument()
    expect(screen.getByText(/had no app to use .*vite: command not found/)).toBeInTheDocument()
    unmount()
    ;(api.getDesk as any).mockResolvedValue(view([repo({ app })], { start_containers: true }))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/Glyph tried to start them/)).toBeInTheDocument()
  })

  it('a run that had its app needs no line', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ app: { at: 1, url: 'http://localhost:8484', why: '' } })]))
    const { container } = render(<DeskStatus projectId="p1" />)
    await screen.findByText(/acme-api · Fix issues/)
    expect(container.querySelector('[data-desk-app]')).toBeNull()
  })

  it('a stopped issue says why it stopped', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ issues: [{ number: 4, title: 'Login', state: 'stopped',
      since: null, session_id: '', pr_number: 0, reason: '', stopped_why: 'could not fetch branch beta',
      url: 'https://github.com/o/r/issues/4' }] })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText('stopped: could not fetch branch beta')).toBeInTheDocument()
  })

  it('a merged fix that waits to deploy says why here, since the issue does not', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ issues: [{ number: 2, title: 'Assets', state: 'deploy-wait',
      since: null, session_id: '', pr_number: 8, reason: 'what the Tester found', stopped_why: 'not deployed: api is ahead',
      url: 'https://github.com/o/r/issues/2' }] })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/: not deployed: api is ahead · PR #8$/)).toBeInTheDocument()
    expect(screen.queryByText(/what the Tester found/)).toBeNull()   // a Tester finding is not a wait reason
  })
  it('a fix nobody could test says a person merges it, and why', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ issues: [{ number: 2, title: 'Assets', state: 'proposed',
      since: null, session_id: '', pr_number: 8, reason: '', stopped_why: 'the full test suite gave no result',
      url: 'https://github.com/o/r/issues/2' }] })]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText('a fix is ready — a person merges it: the full test suite gave no result · PR #8')).toBeInTheDocument()
  })

  it('the brake is said here, and one click lets Glyph go on with the same setting', async () => {
    ;(api.getDesk as any).mockResolvedValueOnce(view([repo({ hunt: true, braked: 3 })])).mockResolvedValue(view([repo({ hunt: true, braked: 0 })]))
    ;(api.setDesk as any).mockResolvedValue({ ok: true })
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/3 fixes in a row did not pass/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Let Glyph go on' }))
    await waitFor(() => expect(api.setDesk).toHaveBeenCalledWith('example__acme-api',
      { mode: 'autopilot', scope: 'all', branch: 'beta', project_id: 'p1' }))
    await waitFor(() => expect(screen.queryByText(/3 fixes in a row/)).toBeNull())
  })

  it('a click that did not go through is said', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ braked: 3 })]))
    ;(api.setDesk as any).mockResolvedValue({ ok: false, error: 'bad desk setting' })
    render(<DeskStatus projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Let Glyph go on' }))
    expect(await screen.findByText(/bad desk setting/)).toBeInTheDocument()
  })

  const setup = (over: object = {}) => ({ state: 'ready', why: '', passed: 11038, failed: 28, no_tests: false, at: 1_800_000_000,
    versions: [{ what: 'Python 3.11', file: 'README.md' }], session_id: 's7', ...over })

  it('says how the repository was set up, from what, and that the tests ran', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ setup: setup() } as never)]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/Setup ready · Python 3\.11 \(README\.md\) · 11,066 tests ran, 28 fail on this branch/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  it('a missing setup says what for, opens its run, and is tried again on a click', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ setup: setup({ state: 'missing', why: 'needs PHP 8.3 (composer.json)' }) } as never)]))
    ;(api.retrySetup as any).mockResolvedValueOnce({ ok: false, error: 'issue desk is not running' }).mockResolvedValue({ ok: true })
    const open = vi.fn()
    render(<DeskStatus projectId="p1" onOpenSession={open} />)
    expect(await screen.findByText(/Setup missing: needs PHP 8\.3 \(composer\.json\)\. Fixes and bug hunts wait\./)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Open setup run' }))
    expect(open).toHaveBeenCalledWith('p1', 's7')
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText(/issue desk is not running/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Trying again')).toBeInTheDocument()
    expect(api.retrySetup).toHaveBeenCalledWith('example__acme-api')
  })

  it('a running setup says its step, how long, and what waits for it', async () => {
    const running = setup({ state: 'running', why: 'Setting up: running its tests in a fresh copy',
                            at: Date.now() / 1000 - 180, versions: [], passed: 0, failed: 0 })
    const issue = (number: number, state: string) => ({ number, title: `t${number}`, state, since: null, session_id: '',
      pr_number: 0, reason: '', stopped_why: '', url: '' })
    ;(api.getDesk as any).mockResolvedValue(view([repo({ setup: running,
      issues: [issue(45, 'queued-fix'), issue(51, 'queued')] } as never)]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/Setting up: running its tests in a fresh copy · 3 min/)).toBeInTheDocument()
    expect(screen.getByText('fix queued — waits for the setup')).toBeInTheDocument()
    expect(screen.getByText('queued — waits for the setup')).toBeInTheDocument()
  })

  it('only the fixes wait for a setup that is missing something', async () => {
    const issue = (number: number, state: string) => ({ number, title: `t${number}`, state, since: null, session_id: '',
      pr_number: 0, reason: '', stopped_why: '', url: '' })
    ;(api.getDesk as any).mockResolvedValue(view([repo({ setup: setup({ state: 'missing', why: 'needs PHP 8.3' }),
      issues: [issue(45, 'queued-fix'), issue(51, 'queued')] } as never)]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText('fix queued — waits for the setup')).toBeInTheDocument()
    expect(screen.getByText('queued — investigated next')).toBeInTheDocument()
  })

  it('a check that gives no number is named', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ setup: setup({ passed: 0, failed: 0, checks: ['npm test'] }) } as never)]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/README\.md\) · npm test passed/)).toBeInTheDocument()
  })

  it('a repository without tests is not said to be proven', async () => {
    ;(api.getDesk as any).mockResolvedValue(view([repo({ setup: setup({ no_tests: true, passed: 0, failed: 0, versions: [] }) } as never)]))
    render(<DeskStatus projectId="p1" />)
    expect(await screen.findByText(/Setup ready · no tests to prove it with/)).toBeInTheDocument()
  })
})
