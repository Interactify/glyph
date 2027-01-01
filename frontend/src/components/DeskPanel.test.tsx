import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { DeskPanel } from './DeskPanel'
import { api } from '../lib/api'
import { useDeskPage } from '../store/deskPage'
import { useProjects } from '../store/projects'
vi.mock('../lib/api')

// 30/11: the person found Parts too full — the issue desk gets its own tab, with everything it needs.
describe('DeskPanel — the issue desk has its own tab', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(api.getParts as any).mockResolvedValue({ parts: [
      { id: 'a', name: 'api', root_dir: '/srv/api', repo_slug: 'o__api', kind: '', is_default: 1 }] })
    ;(api.getGithubRepos as any).mockResolvedValue([{ slug: 'o__api', url: 'https://github.com/o/api',
      local_path: '/srv/api', default_branch: 'master', desk_mode: 'fix', desk_scope: 'all', desk_branch: 'beta',
      desk_project_id: 'p1' }])
    ;(api.getBranches as any).mockResolvedValue({ ok: true, branches: ['beta', 'master'] })
    ;(api.getDesk as any).mockResolvedValue({ ok: true, poll_seconds: 300, error: null, repos: [] })
    ;(api.getDeploys as any).mockResolvedValue({ ok: true, deploys: [] })
    ;(api.getDeskHistory as any).mockResolvedValue({ ok: true, more: 0, items: [],
      totals: { found: 23, merged: 21, now: 0, you: 0, closed: 0, off: 0 } })
    useProjects.setState({ projects: [{ id: 'p1', name: 'Acme', role: '' }] } as never)
    useDeskPage.setState({ pages: {} })
  })
  const settings = () => fireEvent.click(screen.getByRole('button', { name: 'Settings' }))

  it('opens on the work, with the settings one click away and remembered', async () => {
    const { unmount } = render(<DeskPanel projectId="p1" />)
    expect(await screen.findByLabelText('Totals')).toHaveTextContent('23')
    expect(screen.queryByText('Worker')).toBeNull()
    settings()
    expect(screen.queryByLabelText('Totals')).toBeNull()
    unmount()
    render(<DeskPanel projectId="p1" />)
    expect(await screen.findByText('Worker')).toBeInTheDocument()
  })

  it('holds the status, each part’s autopilot, the models and the beta deploy', async () => {
    render(<DeskPanel projectId="p1" />)
    settings()
    expect(await screen.findByText('api')).toBeInTheDocument()
    expect(screen.getByText('Autopilot')).toBeInTheDocument()
    expect(screen.getByText('Worker')).toBeInTheDocument()
    expect(screen.getByText('Tester')).toBeInTheDocument()
    expect(api.getDesk).toHaveBeenCalledWith('p1')
  })

  it('lets the person allow the desk to start the project’s containers — off until they do', async () => {
    ;(api.setDeskContainers as any).mockResolvedValue(undefined)
    render(<DeskPanel projectId="p1" />)
    settings()
    const box = await screen.findByRole('checkbox', { name: /start this project's containers/i })
    expect(box).not.toBeChecked()
    fireEvent.click(box)
    await waitFor(() => expect(api.setDeskContainers).toHaveBeenCalledWith('p1', true))
    await waitFor(() => expect(box).toBeChecked())
  })
})
