// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

// Child panels make their own API calls on mount — stub them out so this test stays focused on
// the "Project folder" picker wiring.
vi.mock('./KnowledgePanel', () => ({ KnowledgePanel: () => null }))
vi.mock('./VariablesPanel', () => ({ VariablesPanel: () => null }))

vi.mock('../lib/api', () => ({
  api: { setProjectRoot: vi.fn(async () => undefined) },
}))

import { ProjectPanel } from './ProjectPanel'
import { useProjects } from '../store/projects'
import { useToasts } from '../store/toasts'
import { api } from '../lib/api'

type Win = { glyph?: { pickFolder?: () => Promise<string>; connection?: { mode?: string } } }

beforeEach(() => {
  vi.clearAllMocks()
  useProjects.setState({ projects: [{ id: 'p1', name: 'A', role: '', root_dir: '' }], selectedId: 'p1' })
})
afterEach(() => { delete (window as Win).glyph })

describe('ProjectPanel folder picker', () => {
  it('fills the input and saves the picked path (desktop, local mode)', async () => {
    ;(window as Win).glyph = { pickFolder: vi.fn(async () => '/picked/path'), connection: { mode: 'local' } }
    const pushSpy = vi.spyOn(useToasts.getState(), 'push')

    render(<ProjectPanel projectId="p1" projectName="A" tab="settings" />)
    fireEvent.click(screen.getByText('Browse…'))

    await waitFor(() => expect(api.setProjectRoot).toHaveBeenCalledWith('p1', '/picked/path'))
    expect((screen.getByPlaceholderText('/absolute/path/to/project') as HTMLInputElement).value).toBe('/picked/path')
    expect(pushSpy).toHaveBeenCalledWith('Project folder saved', 'success')
  })

  it('hides Browse when the desktop bridge is absent (plain browser)', () => {
    render(<ProjectPanel projectId="p1" projectName="A" tab="settings" />)
    expect(screen.queryByText('Browse…')).toBeNull()
  })

  it('hides Browse when connected to a remote server', () => {
    ;(window as Win).glyph = { pickFolder: vi.fn(async () => '/picked/path'), connection: { mode: 'remote' } }
    render(<ProjectPanel projectId="p1" projectName="A" tab="settings" />)
    expect(screen.queryByText('Browse…')).toBeNull()
  })
})
