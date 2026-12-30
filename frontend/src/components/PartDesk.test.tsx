import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { PartDesk, DeskWorker, DeskTester } from './PartDesk'
import { api, type GithubRepo, type Part } from '../lib/api'
import { useRepos } from '../store/repos'
import { useProjects } from '../store/projects'
import { useChatModels } from '../lib/sessionModel'
vi.mock('../lib/api')

const part = (over: Partial<Part> = {}): Part =>
  ({ id: 'pt1', name: 'site', root_dir: '/srv/site', repo_slug: 'o__r', kind: '', is_default: 1, ...over }) as Part

const repo = (over: Partial<GithubRepo> = {}): GithubRepo => ({
  slug: 'o__r', url: 'https://github.com/o/r', local_path: '/srv/site', default_branch: 'main',
  autonomy_level: 'propose', project_id: 'gh', added_at: '', last_synced_at: null,
  desk_mode: 'off', desk_scope: 'all', desk_branch: '', desk_project_id: '', ...over,
})

describe('PartDesk — the issue desk on a part', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(api.getGithubRepos as any).mockResolvedValue([])
    ;(api.setDesk as any).mockResolvedValue({ ok: true })
    useProjects.setState({ projects: [{ id: 'p1', name: 'Acme', role: '' }, { id: 'p2', name: 'Other', role: '' }] } as never)
  })

  it("shows GitHub's refusal instead of an empty picker", async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: false, error: 'gh: Bad credentials (HTTP 401)' })
    useRepos.setState({ repos: [repo()] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    expect(await screen.findByText("GitHub refused Glyph's access — reconnect in Repos")).toBeInTheDocument()
  })

  it('any other branch error is shown as GitHub said it', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: false, error: 'gh: Not Found (HTTP 404)' })
    useRepos.setState({ repos: [repo()] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    expect(await screen.findByText('Could not read branches: gh: Not Found (HTTP 404)')).toBeInTheDocument()
  })

  it('preserves the per-part mode, scope and branch controls without activating on mount', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['main', 'beta'], suggested: '' })
    useRepos.setState({ repos: [repo({ desk_mode: 'fix', desk_branch: 'beta' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)

    expect(screen.getByRole('button', { name: 'Off' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Investigate' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Fix issues' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Autopilot' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'All open' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'New from now on' })).toBeInTheDocument()
    await waitFor(() => expect((screen.getByLabelText('Works on') as HTMLSelectElement).value).toBe('beta'))
    expect(api.linkRepos).not.toHaveBeenCalled()
    expect(api.setDesk).not.toHaveBeenCalled()
  })

  it('a part starts Off and Investigate waits for a branch', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['main', 'beta'], suggested: '' })
    ;(api.getGithubRepos as any).mockResolvedValue([repo()])    // what a reload after a save returns
    useRepos.setState({ repos: [repo()] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    const investigate = await screen.findByRole('button', { name: 'Investigate' })
    expect(screen.getByRole('button', { name: 'Off' })).toHaveAttribute('aria-pressed', 'true')
    expect(investigate).toBeDisabled()
    fireEvent.change(await screen.findByLabelText('Works on'), { target: { value: 'beta' } })
    await waitFor(() => expect(investigate).not.toBeDisabled())
    fireEvent.click(investigate)
    await waitFor(() => expect(api.setDesk).toHaveBeenLastCalledWith(
      'o__r', { mode: 'investigate', scope: 'all', branch: 'beta', project_id: 'p1' }))
  })

  describe('creating the branch to work on', () => {
    async function openForm() {
      ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['main'], suggested: '' })
      ;(api.getGithubRepos as any).mockResolvedValue([repo()])
      useRepos.setState({ repos: [repo()] } as never)
      render(<PartDesk projectId="p1" part={part()} />)
      await screen.findByRole('option', { name: 'main' })
      fireEvent.change(screen.getByLabelText('Works on'), { target: { value: '+create' } })
      return screen.getByLabelText('New branch') as HTMLInputElement
    }

    it('offers beta from the default branch, and choosing it saves nothing yet', async () => {
      expect((await openForm()).value).toBe('beta')
      expect(screen.getByText('from main')).toBeInTheDocument()
      expect(api.setDesk).not.toHaveBeenCalled()
      expect(api.createBranch).not.toHaveBeenCalled()
    })

    it('creates it, picks it, and leaves the desk Off', async () => {
      ;(api.createBranch as any).mockResolvedValue({ ok: true, branch: 'dev', from: 'main', created: true })
      fireEvent.change(await openForm(), { target: { value: 'dev' } })
      fireEvent.click(screen.getByRole('button', { name: 'Create' }))
      await waitFor(() => expect(api.setDesk).toHaveBeenCalledWith(
        'o__r', { mode: 'off', scope: 'all', branch: 'dev', project_id: 'p1' }))
      expect(api.createBranch).toHaveBeenCalledWith('o__r', 'dev')
      expect((screen.getByLabelText('Works on') as HTMLSelectElement).value).toBe('dev')
      expect(screen.queryByLabelText('New branch')).not.toBeInTheDocument()
    })

    it("shows GitHub's refusal at the field and keeps what was typed", async () => {
      ;(api.createBranch as any).mockResolvedValue({ ok: false, error: 'gh: Forbidden (HTTP 403)' })
      const input = await openForm()
      fireEvent.click(screen.getByRole('button', { name: 'Create' }))
      expect(await screen.findByText('gh: Forbidden (HTTP 403)')).toBeInTheDocument()
      expect(input.value).toBe('beta')
      expect(api.setDesk).not.toHaveBeenCalled()
    })

    it('says so when the server cannot be reached, and can be tried again', async () => {
      ;(api.createBranch as any).mockRejectedValue(new Error('offline'))
      await openForm()
      fireEvent.click(screen.getByRole('button', { name: 'Create' }))
      expect(await screen.findByText('Could not reach Glyph')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Create' })).not.toBeDisabled()
    })

    it('Cancel changes nothing', async () => {
      await openForm()
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      expect(screen.queryByLabelText('New branch')).not.toBeInTheDocument()
      expect(api.createBranch).not.toHaveBeenCalled()
      expect(api.setDesk).not.toHaveBeenCalled()
    })
  })

  it('the branch is pre-selected only when the server suggests one', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['main', 'beta'], suggested: 'beta' })
    useRepos.setState({ repos: [repo()] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    await waitFor(() => expect((screen.getByLabelText('Works on') as HTMLSelectElement).value).toBe('beta'))
  })

  it('switching to new issues only keeps the rest', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['beta'], suggested: 'beta' })
    useRepos.setState({ repos: [repo({ desk_mode: 'investigate', desk_branch: 'beta', desk_project_id: 'p1' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'New from now on' }))
    await waitFor(() => expect(api.setDesk).toHaveBeenLastCalledWith(
      'o__r', { mode: 'investigate', scope: 'new', branch: 'beta', project_id: 'p1' }))
  })

  it('a part without a repository links first, and says so when it cannot', async () => {
    ;(api.linkRepos as any).mockResolvedValue({ ok: true, linked: {}, already: [], no_remote: ['site'], missing: [] })
    useRepos.setState({ repos: [] } as never)
    render(<PartDesk projectId="p1" part={part({ repo_slug: null })} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect(await screen.findByText(/no GitHub remote — this part can only be Off/)).toBeInTheDocument()
    expect(api.linkRepos).toHaveBeenCalledWith('p1')
    expect(api.setDesk).not.toHaveBeenCalled()
  })

  it('Fix issues sends mode fix', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['main', 'beta'], suggested: 'beta' })
    useRepos.setState({ repos: [repo({ desk_mode: 'investigate', desk_branch: 'beta', desk_project_id: 'p1' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Fix issues' }))
    await waitFor(() => expect(api.setDesk).toHaveBeenLastCalledWith(
      'o__r', { mode: 'fix', scope: 'all', branch: 'beta', project_id: 'p1' }))
  })

  it('Autopilot sends autopilot', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['main', 'beta'], suggested: 'beta' })
    useRepos.setState({ repos: [repo({ desk_mode: 'investigate', desk_branch: 'beta', desk_project_id: 'p1' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Autopilot' }))
    await waitFor(() => expect(api.setDesk).toHaveBeenLastCalledWith(
      'o__r', { mode: 'autopilot', scope: 'all', branch: 'beta', project_id: 'p1' }))
  })

  it('Fix issues with its own hunt reads as Autopilot, and keeps it when the scope changes', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['beta'], suggested: 'beta' })
    useRepos.setState({ repos: [repo({ desk_mode: 'fix', desk_hunt: 1, desk_branch: 'beta', desk_project_id: 'p1' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    expect(await screen.findByRole('button', { name: 'Autopilot' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Fix issues' })).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(screen.getByRole('button', { name: 'New from now on' }))
    await waitFor(() => expect(api.setDesk).toHaveBeenLastCalledWith(
      'o__r', { mode: 'autopilot', scope: 'new', branch: 'beta', project_id: 'p1' }))
  })

  it('the default branch reads PRs only', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['main', 'beta'], suggested: '' })
    useRepos.setState({ repos: [repo({ desk_mode: 'fix', desk_branch: 'main', desk_project_id: 'p1' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    expect(await screen.findByRole('button', { name: 'Fix issues (PRs only)' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByRole('button', { name: 'Fix issues' })).toBeNull()
  })

  it('shows the last hunt', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['beta'], suggested: 'beta' })
    ;(api.getHunts as any).mockResolvedValue({ ok: true, hunts: [{ part: 'site', last_at: Date.now() / 1000 - 7200, result: 'nothing proven' }] })
    useRepos.setState({ repos: [repo({ desk_mode: 'fix', desk_hunt: 1, desk_branch: 'beta', desk_project_id: 'p1' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    expect(await screen.findByText('Last hunted 2 h ago: nothing proven')).toBeInTheDocument()
  })

  it('shows live hunt status and lets the user trigger Hunt now', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['main', 'beta'], suggested: 'beta' })
    ;(api.getHunts as any).mockResolvedValue({
      ok: true,
      hunts: [{ part: 'site', last_at: Date.now() / 1000 - 300, result: 'filed #1' }],
      status: { state: 'resting', reason: 'Resting after a clean sweep', areas_done: 3, areas_total: 8 },
    })
    ;(api.triggerHunt as any).mockResolvedValue({
      ok: true, queued: true, busy: false,
      status: { state: 'ready', reason: 'Hunt requested — starting on the next idle turn', areas_done: 3, areas_total: 8 },
    })
    useRepos.setState({ repos: [repo({ desk_mode: 'fix', desk_hunt: 1, desk_branch: 'main', desk_project_id: 'p1' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)

    expect(await screen.findByText(/Resting after a clean sweep · 3\/8 areas/)).toBeInTheDocument()
    expect(screen.getByText(/Default branch \(main\)/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Hunt now' }))
    await waitFor(() => expect(api.triggerHunt).toHaveBeenCalledWith('o__r'))
    expect(await screen.findByText(/Hunt requested — starting on the next idle turn/)).toBeInTheDocument()
  })

  it('disables Hunt now when capped on open finds', async () => {
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['beta'], suggested: 'beta' })
    ;(api.getHunts as any).mockResolvedValue({
      ok: true,
      hunts: [],
      status: { state: 'capped', reason: '3/3 open finds — merge or close one to continue', open_found: 3, max_open_found: 3 },
    })
    useRepos.setState({ repos: [repo({ desk_mode: 'fix', desk_hunt: 1, desk_branch: 'beta', desk_project_id: 'p1' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)

    expect(await screen.findByText(/3\/3 open finds/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Hunt now' })).toBeDisabled()
  })

  it('a repository set in another project is shown, not editable', async () => {
    useRepos.setState({ repos: [repo({ desk_mode: 'investigate', desk_branch: 'beta', desk_project_id: 'p2' })] } as never)
    render(<PartDesk projectId="p1" part={part()} />)
    expect(await screen.findByText('Investigate (set in Other)')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Off' })).toBeNull()
  })
})

describe('DeskWorker — the project’s Worker model', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(api.setProjectWorker as any).mockResolvedValue(undefined)
    useChatModels.setState({ listing: { follow: { ref: '' }, servers: [
      { id: 'srv', name: 'Router', reachable: true, models: [
        { id: 'm', ref: 'srv::m', status: 'ready', context: null, concurrent_with_video: null }] }] } } as never)
    useProjects.setState({ projects: [{ id: 'p1', name: 'Acme', role: '', desk_worker_model: '' }] } as never)
  })

  it('the Worker picker saves to the project, and inherit sends empty', async () => {
    render(<DeskWorker projectId="p1" />)
    const select = screen.getByLabelText('Worker') as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'srv::m' } })
    await waitFor(() => expect(api.setProjectWorker).toHaveBeenCalledWith('p1', 'srv::m'))
    fireEvent.change(select, { target: { value: '' } })
    await waitFor(() => expect(api.setProjectWorker).toHaveBeenLastCalledWith('p1', ''))
  })
})

describe('DeskTester — the project’s Tester model', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(api.setProjectTester as any).mockResolvedValue(undefined)
    useChatModels.setState({ listing: { follow: { ref: '' }, servers: [
      { id: 'srv', name: 'Router', reachable: true, models: [
        { id: 'judge', ref: 'srv::judge', status: 'ready', context: null, concurrent_with_video: null }] }] } } as never)
    useProjects.setState({ projects: [{ id: 'p1', name: 'Acme', role: '', desk_tester_model: '' }] } as never)
  })

  it('the Tester picker saves and inherit sends empty', async () => {
    render(<DeskTester projectId="p1" />)
    const select = screen.getByLabelText('Tester') as HTMLSelectElement
    expect(screen.getByRole('option', { name: 'inherit · Verification' })).toBeInTheDocument()
    fireEvent.change(select, { target: { value: 'srv::judge' } })
    await waitFor(() => expect(api.setProjectTester).toHaveBeenCalledWith('p1', 'srv::judge'))
    fireEvent.change(select, { target: { value: '' } })
    await waitFor(() => expect(api.setProjectTester).toHaveBeenLastCalledWith('p1', ''))
  })
})
