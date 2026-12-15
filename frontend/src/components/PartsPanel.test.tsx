import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { PartsPanel } from './PartsPanel'
import { api } from '../lib/api'
import { useParts } from '../store/parts'
import { useConfirm } from '../store/confirm'
vi.mock('../lib/api')

const part = (id: string, name: string, over = {}) => ({
  id, name, root_dir: `/srv/${name}`, repo_slug: null, kind: '', is_default: 0, ...over,
})

// The desktop bridge the native folder picker comes from. Absent in a plain browser, and present but
// unusable against a remote server, where the picked path is local and the root is resolved server-side.
function bridge(pickFolder: () => Promise<string>, mode = 'local') {
  ;(window as unknown as { glyph?: unknown }).glyph = { pickFolder, connection: { mode } }
}

async function openAddForm() {
  fireEvent.click(await screen.findByRole('button', { name: /add part/i }))
}

describe('PartsPanel', () => {
  beforeEach(() => vi.resetAllMocks())
  afterEach(() => { delete (window as unknown as { glyph?: unknown }).glyph })

  it('lists each part with its directory and marks the default', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [
      part('a', 'backend', { is_default: 1 }), part('b', 'website'),
    ] })
    render(<PartsPanel projectId="p1" />)
    expect(await screen.findByText('backend')).toBeInTheDocument()
    expect(screen.getByText('/srv/website')).toBeInTheDocument()
    // the badge marks the default part — exact match, so the "Make default" button doesn't satisfy it
    expect(screen.getByText('default')).toBeInTheDocument()
    // and only the non-default part offers promotion — in its row menu (redesign A2 Task 5)
    const menus = screen.getAllByRole('button', { name: 'Part actions' })
    expect(menus).toHaveLength(2)
    fireEvent.click(menus[0])
    expect(screen.queryByRole('menuitem', { name: /make default/i })).toBeNull()
    fireEvent.click(menus[0])
    fireEvent.click(menus[1])
    expect(screen.getAllByRole('menuitem', { name: /make default/i })).toHaveLength(1)
  })

  it('Parts › Part actions › make-default', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [part('a', 'backend', { is_default: 1 }), part('b', 'website')] })
    render(<PartsPanel projectId="p1" />)
    await screen.findByText('website')
    const makeDefault = vi.spyOn(useParts.getState(), 'makeDefault').mockResolvedValue(undefined as never)
    fireEvent.click(screen.getAllByRole('button', { name: 'Part actions' })[1])
    fireEvent.click(screen.getByRole('menuitem', { name: 'Make default' }))
    expect(makeDefault).toHaveBeenCalledWith('p1', 'b')
  })

  it('Parts › Part actions › remove', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [part('a', 'backend', { is_default: 1 })] })
    render(<PartsPanel projectId="p1" />)
    await screen.findByText('backend')
    const removePart = vi.spyOn(useParts.getState(), 'remove').mockResolvedValue(undefined as never)
    fireEvent.click(screen.getByRole('button', { name: 'Part actions' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Remove' }))
    // it still asks first
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    act(() => useConfirm.getState().respond(true))
    await waitFor(() => expect(removePart).toHaveBeenCalledWith('p1', 'a'))
  })

  it('adds a part and reloads', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.addPart as any).mockResolvedValue({ ok: true, part: part('a', 'backend') })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: /add part/i }))
    fireEvent.change(screen.getByPlaceholderText(/name/i), { target: { value: 'backend' } })
    fireEvent.change(screen.getByPlaceholderText(/director/i), { target: { value: '/srv/backend' } })
    fireEvent.click(screen.getByRole('button', { name: /^save$/i }))
    await waitFor(() => expect(api.addPart).toHaveBeenCalledWith(
      'p1', { name: 'backend', root_dir: '/srv/backend' }))
  })

  it('offers no folder picker when there is no desktop bridge', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    render(<PartsPanel projectId="p1" />)
    await openAddForm()
    expect(screen.queryByRole('button', { name: /browse/i })).not.toBeInTheDocument()
    // typing a path by hand still works — the browser must not be left worse off
    expect(screen.getByPlaceholderText(/director/i)).toBeInTheDocument()
  })

  it('hides the folder picker when connected to a remote server', async () => {
    bridge(async () => '/srv/backend', 'remote')
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    render(<PartsPanel projectId="p1" />)
    await openAddForm()
    expect(screen.queryByRole('button', { name: /browse/i })).not.toBeInTheDocument()
  })

  it('fills the directory from the picker and names the part after the folder', async () => {
    bridge(async () => '/srv/render-nodes')
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    render(<PartsPanel projectId="p1" />)
    await openAddForm()
    fireEvent.click(screen.getByRole('button', { name: /browse/i }))
    await waitFor(() =>
      expect(screen.getByPlaceholderText(/director/i)).toHaveValue('/srv/render-nodes'))
    expect(screen.getByPlaceholderText(/name/i)).toHaveValue('render-nodes')
  })

  it('does not overwrite a name you already typed', async () => {
    bridge(async () => '/srv/render-nodes')
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    render(<PartsPanel projectId="p1" />)
    await openAddForm()
    fireEvent.change(screen.getByPlaceholderText(/name/i), { target: { value: 'workers' } })
    fireEvent.click(screen.getByRole('button', { name: /browse/i }))
    await waitFor(() =>
      expect(screen.getByPlaceholderText(/director/i)).toHaveValue('/srv/render-nodes'))
    expect(screen.getByPlaceholderText(/name/i)).toHaveValue('workers')
  })

  it('says what a solution is when there are no parts yet', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    render(<PartsPanel projectId="p1" />)
    expect(await screen.findByText(/no parts yet/i)).toBeInTheDocument()
  })

  it('shows the linked repository on a part that has one', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [
      part('a', 'acme-api', { repo_slug: 'example__acme-api' }),
    ] })
    render(<PartsPanel projectId="p1" />)
    expect(await screen.findByText('example__acme-api')).toBeInTheDocument()
  })

  it('asks the backend to link repositories for every part', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.linkRepos as any).mockResolvedValue({
      ok: true, linked: {}, already: [], no_remote: [], missing: [],
    })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: /link repositories/i }))
    await waitFor(() => expect(api.linkRepos).toHaveBeenCalledWith('p1'))
  })

  it('reports every part, not just the ones that linked', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.linkRepos as any).mockResolvedValue({
      ok: true,
      linked: { 'acme-api': 'example__acme-api' },
      already: ['acme-render-v2'],
      no_remote: ['acme.example'],
      missing: [],
    })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: /link repositories/i }))
    // the linked part
    expect(await screen.findByText(/acme-api/)).toBeInTheDocument()
    // a part that was already linked on an earlier run — not a failure
    expect(screen.getByText(/acme-render-v2/)).toBeInTheDocument()
    // and the part with no GitHub remote must still be named, not silently dropped
    expect(screen.getByText(/acme\.example/)).toBeInTheDocument()
  })
})

// 30/11: Parts is only the parts — the issue desk moved to its own tab.
describe('PartsPanel — only the parts', () => {
  beforeEach(() => vi.resetAllMocks())

  it('has no issue desk controls, and links repositories under that name', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [part('a', 'api', { repo_slug: 'o__api' })] })
    render(<PartsPanel projectId="p1" />)
    expect(await screen.findByText('api')).toBeInTheDocument()
    expect(screen.queryByText('Autopilot')).toBeNull()
    expect(screen.queryByText('Worker')).toBeNull()
    expect(screen.getByRole('button', { name: 'Link repositories' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Connect to GitHub' })).toBeNull()
  })
})
