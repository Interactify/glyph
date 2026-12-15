import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'

// The embedded panels each load from their own endpoints on mount. Stub them so this file is about
// one thing: what the Settings tab holds.
vi.mock('./KnowledgePanel', () => ({ KnowledgePanel: () => <div data-testid="knowledge-panel" /> }))
vi.mock('./DevEnvPanel', () => ({ DevEnvPanel: () => null }))
vi.mock('./PartsPanel', () => ({ PartsPanel: () => null }))
vi.mock('./ResetProjectCard', () => ({
  ResetProjectCard: ({ projectId }: { projectId: string | null }) => (
    <button data-testid="reset-card">{projectId}</button>
  ),
}))

import { ProjectPanel } from './ProjectPanel'
import { useKnowledge } from '../store/knowledge'
import { useProjects } from '../store/projects'

const settings = () => render(<ProjectPanel projectId="p1" projectName="Media" tab="settings" />)

describe('ProjectPanel — Settings', () => {
  beforeEach(() => {
    useProjects.setState({ projects: [{ id: 'p1', name: 'Media', role: '' }], selectedId: 'p1' })
    useKnowledge.setState({ projectId: 'p1', memoryEnabled: true })
  })

  it('holds the folder, thinking depth, memory switch, memory and the reset', () => {
    settings()
    expect(screen.getByPlaceholderText('/absolute/path/to/project')).toBeInTheDocument()
    expect(screen.getByText('Thinking depth')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: /use project memory/i })).toBeChecked()
    expect(screen.getByTestId('knowledge-panel')).toBeInTheDocument()
    expect(screen.getByText('Start over')).toBeInTheDocument()
  })

  it('folds Start over closed, scoped to this project', () => {
    settings()
    const details = screen.getByText('Start over').closest('details')!
    expect(details).not.toHaveAttribute('open')
    fireEvent.click(screen.getByText('Start over'))
    expect(screen.getByTestId('reset-card')).toHaveTextContent('p1')
  })

  it('turning memory off asks the store and says the facts are not used', async () => {
    const setMemoryEnabled = vi.fn(async (on: boolean) => { useKnowledge.setState({ memoryEnabled: on }) })
    useKnowledge.setState({ setMemoryEnabled })
    settings()
    fireEvent.click(screen.getByRole('checkbox', { name: /use project memory/i }))
    expect(setMemoryEnabled).toHaveBeenCalledWith(false)
    expect(await screen.findByText(/these facts are not used/i)).toBeInTheDocument()
  })

  it('shows none of the removed sections', () => {
    settings()
    for (const gone of [/preview url/i, /^goal$/i, /business picture/i, /surfaces/i,
                        /what glyph could not do/i, /variables/i]) {
      expect(screen.queryByText(gone)).toBeNull()
    }
  })
})
