import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { NewChatDialog } from './NewChatDialog'
import { useNewChat } from '../store/newChat'
import { useProjects } from '../store/projects'
import { useOpenChats } from '../store/openChats'
import { useParts } from '../store/parts'
import { api, NO_PROJECT_ID, type OpenChat, type Project } from '../lib/api'

const proj = (id: string, name: string) => ({ id, name, role: '' }) as Project
const chat = (id: string, project_id: string, updated_at: string) =>
  ({ id, project_id, title: id, project_name: '', project_hidden: 0, updated_at }) as unknown as OpenChat

let onOpenProject = vi.fn()
function setup(mode: 'pick' | 'new-project-only' = 'pick') {
  const onOpenSession = vi.fn()
  onOpenProject = vi.fn()
  render(<NewChatDialog onOpenSession={onOpenSession} onOpenProject={onOpenProject} />)
  act(() => useNewChat.getState().open(mode))
  return onOpenSession
}
const labels = () => screen.getAllByRole('option').map((o) => o.textContent)

beforeEach(() => {
  vi.restoreAllMocks()
  useNewChat.setState({ isOpen: false, mode: 'pick' })
  useProjects.setState({ projects: [proj('a', 'Alpha'), proj('b', 'Beta'), proj('c', 'Gamma')], selectedId: 'a' })
  useOpenChats.setState({ chats: [chat('s1', 'b', '2026-01-02'), chat('s2', 'a', '2026-01-01')] })
  useParts.setState({ parts: [], selectedId: null })
})

afterEach(() => {
  delete (window as { glyph?: unknown }).glyph
})

describe('NewChatDialog', () => {
  it('pick mode lists No project first, then projects by most recent activity, then "+ New project…"', () => {
    setup()
    expect(labels()).toEqual(['No project', 'Beta', 'Alpha', 'Gamma', '+ New project…'])
  })

  it('typing filters the list by project name', () => {
    setup()
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'gam' } })
    expect(labels()).toEqual(['Gamma'])
  })

  it('choosing a project creates a session there and opens it', async () => {
    useParts.setState({ parts: [{ id: 'p1' } as never], selectedId: 'p1' })
    const create = vi.spyOn(api, 'createSession').mockResolvedValue({ id: 'new1' } as never)
    const open = setup()
    fireEvent.click(screen.getByRole('option', { name: 'Alpha' }))
    await waitFor(() => expect(open).toHaveBeenCalledWith('a', 'new1'))
    expect(create).toHaveBeenCalledWith('a', 'New chat', 'p1')
    expect(useNewChat.getState().isOpen).toBe(false)
  })

  it('passes no part when the selected part is not this project\'s', async () => {
    useParts.setState({ parts: [{ id: 'p1' } as never], selectedId: 'p1' })
    const create = vi.spyOn(api, 'createSession').mockResolvedValue({ id: 'new1' } as never)
    setup()
    fireEvent.click(screen.getByRole('option', { name: 'Beta' }))
    await waitFor(() => expect(create).toHaveBeenCalledWith('b', 'New chat', undefined))
  })

  it('choosing No project creates the session in "no-project"', async () => {
    const create = vi.spyOn(api, 'createSession').mockResolvedValue({ id: 'n1' } as never)
    const open = setup()
    fireEvent.click(screen.getByRole('option', { name: 'No project' }))
    await waitFor(() => expect(open).toHaveBeenCalledWith(NO_PROJECT_ID, 'n1'))
    expect(create).toHaveBeenCalledWith(NO_PROJECT_ID, 'New chat', undefined)
  })

  it('"+ New project…" shows name + folder fields; submit creates the project, then a chat in it', async () => {
    const createProject = vi.spyOn(api, 'createProject').mockResolvedValue(proj('z', 'Zed'))
    const create = vi.spyOn(api, 'createSession').mockResolvedValue({ id: 'zs' } as never)
    const open = setup()
    fireEvent.click(screen.getByRole('option', { name: '+ New project…' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Zed' } })
    fireEvent.change(screen.getByLabelText('Folder'), { target: { value: '/tmp/zed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(open).toHaveBeenCalledWith('z', 'zs'))
    expect(createProject).toHaveBeenCalledWith('Zed', '', '/tmp/zed')
    expect(useProjects.getState().selectedId).toBe('a')
    expect(create).toHaveBeenCalledWith('z', 'New chat', undefined)
  })

  it('new-project-only mode creates the project, starts no chat, and opens the project\'s page', async () => {
    vi.spyOn(api, 'createProject').mockResolvedValue(proj('z', 'Zed'))
    const create = vi.spyOn(api, 'createSession').mockResolvedValue({ id: 'zs' } as never)
    const open = setup('new-project-only')
    expect(screen.queryByRole('option')).toBeNull()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Zed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(useNewChat.getState().isOpen).toBe(false))
    expect(create).not.toHaveBeenCalled()
    expect(open).not.toHaveBeenCalled()
    expect(onOpenProject).toHaveBeenCalledWith('z')
    expect(useProjects.getState().projects.map((p) => p.id)).toContain('z')
  })

  it('Escape closes; arrow keys + Enter pick, and keys never reach window', async () => {
    vi.spyOn(api, 'createSession').mockResolvedValue({ id: 'n1' } as never)
    const seen = vi.fn()
    window.addEventListener('keydown', seen)
    const open = setup()
    const input = screen.getByRole('textbox')
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(open).toHaveBeenCalledWith('b', 'n1'))
    act(() => useNewChat.getState().open('pick'))
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Escape' })
    expect(useNewChat.getState().isOpen).toBe(false)
    expect(seen).not.toHaveBeenCalled()
    act(() => useNewChat.getState().open('pick'))
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'k', metaKey: true })
    expect(useNewChat.getState().isOpen).toBe(false)
    expect(seen).not.toHaveBeenCalled()
    window.removeEventListener('keydown', seen)
  })
})

describe('NewChatDialog retries', () => {
  it('a failed chat after a made project retries only the chat, never a second project', async () => {
    const createProject = vi.spyOn(api, 'createProject').mockResolvedValue(proj('z', 'Zed'))
    const create = vi.spyOn(api, 'createSession')
      .mockRejectedValueOnce(new Error('boom')).mockResolvedValue({ id: 'zs' } as never)
    const open = setup()
    fireEvent.click(screen.getByRole('option', { name: '+ New project…' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Zed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(open).toHaveBeenCalledWith('z', 'zs'))
    expect(createProject).toHaveBeenCalledTimes(1)
  })

  it('never offers the old project\'s part to a new project', async () => {
    useParts.setState({ parts: [{ id: 'p1' } as never], selectedId: 'p1' })
    vi.spyOn(api, 'createProject').mockResolvedValue(proj('z', 'Zed'))
    const create = vi.spyOn(api, 'createSession').mockResolvedValue({ id: 'zs' } as never)
    setup()
    fireEvent.click(screen.getByRole('option', { name: '+ New project…' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Zed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(create).toHaveBeenCalledWith('z', 'New chat', undefined))
  })
})

describe('NewChatDialog folder picker', () => {
  it('uses the native picker in local desktop mode and fills folder + empty name', async () => {
    const pickFolder = vi.fn(async () => '/Users/alice/web/fresh-app')
    ;(window as { glyph?: unknown }).glyph = { pickFolder, connection: { mode: 'local' } }
    setup('new-project-only')
    fireEvent.click(screen.getByRole('button', { name: /browse/i }))
    await waitFor(() => expect(screen.getByLabelText('Folder')).toHaveValue('/Users/alice/web/fresh-app'))
    expect(screen.getByLabelText('Name')).toHaveValue('fresh-app')
  })

  it('does not overwrite a typed project name when picking a folder', async () => {
    const pickFolder = vi.fn(async () => '/Users/alice/web/fresh-app')
    ;(window as { glyph?: unknown }).glyph = { pickFolder, connection: { mode: 'local' } }
    setup('new-project-only')
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Custom Name' } })
    fireEvent.click(screen.getByRole('button', { name: /browse/i }))
    await waitFor(() => expect(screen.getByLabelText('Folder')).toHaveValue('/Users/alice/web/fresh-app'))
    expect(screen.getByLabelText('Name')).toHaveValue('Custom Name')
  })

  it('opens the in-app server folder picker in a plain browser (and remote mode) with New folder support', async () => {
    vi.spyOn(api, 'listFsDirs')
      .mockResolvedValueOnce({
        path: '/Users/alice/web', parent: '/Users/alice', home: '/Users/alice',
        dirs: [{ name: 'existing', path: '/Users/alice/web/existing' }],
      })
      .mockResolvedValueOnce({
        path: '/Users/alice/web/new-proj', parent: '/Users/alice/web', home: '/Users/alice', dirs: [],
      })
    vi.spyOn(api, 'createFsDir').mockResolvedValue({
      ok: true, path: '/Users/alice/web/new-proj', name: 'new-proj',
    })

    setup('new-project-only')
    fireEvent.click(screen.getByRole('button', { name: /browse/i }))
    expect(await screen.findByRole('dialog', { name: 'Choose folder' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /new folder/i }))
    const input = screen.getByLabelText('New folder name')
    fireEvent.change(input, { target: { value: 'new-proj' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    await waitFor(() => expect(api.createFsDir).toHaveBeenCalledWith('/Users/alice/web', 'new-proj'))
    fireEvent.click(screen.getByRole('button', { name: 'Choose this folder' }))

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Choose folder' })).toBeNull())
    expect(screen.getByLabelText('Folder')).toHaveValue('/Users/alice/web/new-proj')
    expect(screen.getByLabelText('Name')).toHaveValue('new-proj')
    expect(useNewChat.getState().isOpen).toBe(true)
  })
})
