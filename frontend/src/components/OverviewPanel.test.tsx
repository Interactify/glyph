import { render, screen, fireEvent, within, waitFor, act } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { OverviewPanel } from './OverviewPanel'
import { useOverview } from '../store/overview'
import { useProjects } from '../store/projects'
import { useConfirm } from '../store/confirm'
import { useToasts } from '../store/toasts'

const realProjectsDelete = useProjects.getState().delete

vi.mock('../lib/api', () => ({ NO_PROJECT_ID: 'no-project', api: {
  getOverview: vi.fn(async () => ({ projects: useOverview.getState().projects, paused: false })),
  getDesk: vi.fn(async (pid: string) => ({ ok: true, poll_seconds: 300, error: null, repos: pid !== 'p1' ? [] : [{
    slug: 'o__api', mode: 'fix', scope: 'all', branch: 'beta', checked_at: Date.now() / 1000, ok: true, error: '',
    seen: 0, issues: [], skipped: [] }] })),
} }))

beforeEach(() => {
  useOverview.setState({ paused: false, projects: [] })
  useToasts.setState({ toasts: [] })
  useProjects.setState({ delete: realProjectsDelete } as never)
})

describe('the overview says who needs you, in every project (C4 final fix I4)', () => {
  it('lists each waiting session with ◆ and its count, and opens it', () => {
    const open = vi.fn()
    useOverview.setState({ paused: false, projects: [
      { id: 'p1', name: 'Alpha', running: [], queued: 0, needs_you: [] },
      { id: 'p2', name: 'Beta', running: [{ session_id: 'sB', title: 'Build it' }], queued: 0,
        needs_you: [{ session_id: 'sB', title: 'Build it', count: 2 }] },
    ] })
    render(<OverviewPanel onOpenSession={open} />)
    const row = document.querySelector('[data-needs-you]') as HTMLElement
    expect(row).not.toBeNull()
    expect(row.textContent).toContain('◆')
    expect(row.textContent).toContain('Build it')
    expect(row.textContent).toContain('2 prompts wait for you')
    expect(screen.getAllByRole('img', { name: 'needs you' }).length).toBe(1)
    fireEvent.click(row)
    expect(open).toHaveBeenCalledWith('p2', 'sB')
  })

  it('says nothing about a project where nobody waits', () => {
    useOverview.setState({ paused: false, projects: [{ id: 'p1', name: 'Alpha', running: [], queued: 0 }] })
    render(<OverviewPanel />)
    expect(document.querySelector('[data-needs-you]')).toBeNull()
  })
})

// The project page's way in for a project with no open chat (the sidebar's badge needs a row).
describe('the overview opens a project from its name', () => {
  it('a project name is a button that opens that project', () => {
    const onOpenProject = vi.fn()
    useOverview.setState({ paused: false, projects: [
      { id: 'p1', name: 'Alpha', running: [], queued: 0 },
      { id: 'no-project', name: 'No project', running: [], queued: 0 },
    ] })
    render(<OverviewPanel onOpenProject={onOpenProject} />)
    const name = screen.getByRole('button', { name: 'Alpha' })
    expect(name.closest('h2')).not.toBeNull()
    // names what the page holds now: Improve went on 2026-11-28
    expect(name).toHaveAttribute('title', 'Open the project (parts, dev env, settings)')
    fireEvent.click(name)
    expect(onOpenProject).toHaveBeenCalledWith('p1')
    // the hidden project has no page to open
    expect(screen.queryByRole('button', { name: 'No project' })).toBeNull()
    expect(screen.getByText('No project')).toBeTruthy()
  })
})

describe('the overview deletes a project from its card', () => {
  it('each real project card has Delete project… behind its menu; the No-project card has none', async () => {
    useProjects.setState({ projects: [{ id: 'p1', name: 'Alpha', role: '' }], selectedId: 'p1', delete: vi.fn(async () => {}) } as never)
    useConfirm.setState({ open: false, opts: null, resolve: null, checked: false } as never)
    useOverview.setState({ paused: false, projects: [
      { id: 'p1', name: 'Alpha', running: [], queued: 0 },
      { id: 'no-project', name: 'No project', running: [], queued: 0 },
    ] })
    render(<OverviewPanel onOpenProject={vi.fn()} />)
    const cards = Array.from(document.querySelectorAll('section'))
    expect(cards[1].querySelector('[aria-label="Project actions"]')).toBeNull()
    fireEvent.click(within(cards[0]).getByRole('button', { name: 'Project actions' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Delete project/ }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    expect(useConfirm.getState().opts?.title).toBe('Delete "Alpha"?')
    await act(async () => { useConfirm.getState().respond(true) })
    await waitFor(() => expect(useProjects.getState().delete).toHaveBeenCalledWith('p1'))
  })
})

// 30/11: a running row was plain text — the desk's run showed as "running" with no way into it.
describe('the overview opens what runs', () => {
  it('a running session is a button that opens it', () => {
    const open = vi.fn()
    useOverview.setState({ paused: false, projects: [
      { id: 'p1', name: 'Acme', running: [{ session_id: 's1', title: '🔎 #1 investigate · api' }], queued: 0 },
    ] })
    render(<OverviewPanel onOpenSession={open} />)
    fireEvent.click(screen.getByRole('button', { name: /#1 investigate/ }))
    expect(open).toHaveBeenCalledWith('p1', 's1')
  })
})

describe('the overview leads to the issue desk', () => {
  it("the desk's status opens the project's Issue desk tab", async () => {
    const onOpenProject = vi.fn()
    useOverview.setState({ paused: false, projects: [{ id: 'p1', name: 'Acme', running: [], queued: 0 }] })
    render(<OverviewPanel onOpenProject={onOpenProject} />)
    fireEvent.click(await screen.findByRole('button', { name: /open the issue desk/i }))
    expect(onOpenProject).toHaveBeenCalledWith('p1', 'desk')
  })
})

describe('overview project maintenance', () => {
  it('shows compact folder/count metadata and a visible keyboard Manage project action', () => {
    const onOpenProject = vi.fn()
    useOverview.setState({ paused: false, projects: [
      { id: 'p1', name: 'Alpha', running: [], queued: 1, root_dir: '/work/alpha', session_count: 2, part_count: 3 },
      { id: 'no-project', name: 'No project', running: [], queued: 0 },
    ] })
    render(<OverviewPanel onOpenProject={onOpenProject} />)

    const card = screen.getByText('/work/alpha').closest('section') as HTMLElement
    expect(card).toHaveTextContent('Folder')
    expect(card).toHaveTextContent('Sessions')
    expect(card).toHaveTextContent('2')
    expect(card).toHaveTextContent('Parts')
    expect(card).toHaveTextContent('3')
    expect(card.querySelector('[data-project-metadata]')).toHaveClass('flex-wrap')
    const manage = within(card).getByRole('button', { name: 'Manage project' })
    expect(manage).toHaveAttribute('type', 'button')
    expect(manage).not.toHaveClass('opacity-0')
    fireEvent.click(manage)
    expect(onOpenProject).toHaveBeenCalledWith('p1')

    const noProject = screen.getByText('No project').closest('section') as HTMLElement
    expect(within(noProject).queryByRole('button', { name: 'Manage project' })).toBeNull()
    expect(within(noProject).queryByRole('button', { name: 'Project actions' })).toBeNull()
    expect(noProject.querySelector('[data-project-metadata]')).toBeNull()
  })

  it('shows the server refusal in the existing error toast without deleting locally', async () => {
    const deleteMock = vi.fn().mockRejectedValue(new Error('shift starting'))
    useProjects.setState({ projects: [{ id: 'p1', name: 'Alpha', role: '' }], selectedId: 'p1', delete: deleteMock } as never)
    useConfirm.setState({ open: false, opts: null, resolve: null, checked: false } as never)
    useOverview.setState({ paused: false, projects: [{ id: 'p1', name: 'Alpha', running: [], queued: 0 }] })
    render(<OverviewPanel onOpenProject={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: 'Project actions' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Delete project/ }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    await act(async () => { useConfirm.getState().respond(true) })

    await waitFor(() => expect(useToasts.getState().toasts).toContainEqual(expect.objectContaining({ text: 'shift starting', type: 'error' })))
    expect(useProjects.getState().projects.map((p) => p.id)).toEqual(['p1'])
    expect(useOverview.getState().projects.map((p) => p.id)).toEqual(['p1'])
  })
})
