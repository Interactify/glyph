import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'

// Same two edges App.test.tsx stops at the door: every network call, and nothing else. The tab
// panels are deliberately NOT stubbed here — this file is about whether choosing a view really
// puts that view on screen, and a stub would answer that question for us.
vi.mock('../lib/api', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, name: string) => (name === 'screenshotUrl' ? () => '' : () => Promise.resolve([])),
  }),
}))

import { ProjectPanel, PROJECT_TABS, type ProjectTab } from './ProjectPanel'
import { useKnowledge } from '../store/knowledge'
import { useProjects } from '../store/projects'

function quiet(store: { setState: (patch: Record<string, unknown>) => void }, ...names: string[]) {
  const patch: Record<string, unknown> = {}
  for (const n of names) patch[n] = vi.fn(async () => ({}))
  store.setState(patch)
}

const trigger = () => screen.getByRole('button', { name: /^view /i })
const SETTINGS = /absolute path to this project's code/i
const PARTS = /one repository each/i

describe('ProjectPanel — Parts, Issue desk, Dev env and Settings', () => {
  beforeEach(() => {
    // Settings mounts KnowledgePanel, whose `load` reaches the network with a RAW `fetch` this
    // file's `../lib/api` mock does not cover; quieted so the rejection cannot land outside a test.
    quiet(useKnowledge, 'load')
    useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }], selectedId: 'p1' })
  })

  // Written out, not read back from PROJECT_TABS: a destination that vanishes has to break something.
  const FOUR: ProjectTab[] = ['parts', 'desk', 'devenv', 'settings']

  it('offers exactly Parts, Issue desk, Dev env and Settings', () => {
    expect(PROJECT_TABS.map((t) => t.id)).toEqual(FOUR)
    render(<ProjectPanel projectId="p1" projectName="Glyph" />)
    fireEvent.click(trigger())
    expect(screen.getAllByRole('menuitem').map((m) => m.textContent)).toEqual(['Parts', 'Issue desk', 'Dev env', 'Settings'])
  })

  it('opens on Parts', async () => {
    render(<ProjectPanel projectId="p1" projectName="Glyph" />)
    expect(trigger()).toHaveTextContent('Parts')
    await waitFor(() => expect(screen.getByText(PARTS)).toBeInTheDocument())
  })

  // Asserted on the tab's own CONTENT — a class or an aria attribute would pass on a control wired
  // to nothing.
  it('puts the chosen view on screen, and takes the old one away', async () => {
    render(<ProjectPanel projectId="p1" projectName="Glyph" />)
    fireEvent.click(trigger())
    fireEvent.click(screen.getByRole('menuitem', { name: 'Settings' }))
    await waitFor(() => expect(screen.getByText(SETTINGS)).toBeInTheDocument())
    expect(screen.queryByText(PARTS)).not.toBeInTheDocument()
    expect(trigger()).toHaveTextContent('Settings')
  })

  it('names the tab it was steered to from outside', () => {
    render(<ProjectPanel projectId="p1" projectName="Glyph" tab="settings" onTabChange={vi.fn()} />)
    expect(trigger()).toHaveTextContent('Settings')
  })

  it('tells its parent when the view was changed from in here', () => {
    const onTabChange = vi.fn()
    render(<ProjectPanel projectId="p1" projectName="Glyph" tab="settings" onTabChange={onTabChange} />)
    fireEvent.click(trigger())
    fireEvent.click(screen.getByRole('menuitem', { name: 'Dev env' }))
    expect(onTabChange).toHaveBeenCalledWith('devenv')
  })
})
