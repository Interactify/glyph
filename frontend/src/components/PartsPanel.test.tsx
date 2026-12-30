import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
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

  it('uses the folder-picker fallback in a plain browser', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.listFsDirs as any)
      .mockResolvedValueOnce({
        path: '/srv', parent: '/', home: '/srv', dirs: [{ name: 'backend', path: '/srv/backend' }],
      })
      .mockResolvedValueOnce({
        path: '/srv/backend', parent: '/srv', home: '/srv', dirs: [],
      })
    render(<PartsPanel projectId="p1" />)
    await openAddForm()
    fireEvent.click(screen.getByRole('button', { name: /browse/i }))
    expect(await screen.findByRole('dialog', { name: 'Choose folder' })).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'backend' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Choose this folder' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Choose this folder' }))
    await waitFor(() => expect(screen.getByPlaceholderText(/director/i)).toHaveValue('/srv/backend'))
    expect(screen.getByPlaceholderText(/name/i)).toHaveValue('backend')
  })

  it('uses the folder-picker fallback when connected to a remote server', async () => {
    const pickFolder = vi.fn(async () => '/local/backend')
    bridge(pickFolder, 'remote')
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.listFsDirs as any).mockResolvedValue({
      path: '/srv', parent: '/', home: '/srv', dirs: [],
    })
    render(<PartsPanel projectId="p1" />)
    await openAddForm()
    fireEvent.click(screen.getByRole('button', { name: /browse/i }))
    expect(await screen.findByRole('dialog', { name: 'Choose folder' })).toBeInTheDocument()
    expect(pickFolder).not.toHaveBeenCalled()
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

  it('reports every part with its linking status and keeps the aggregate summary', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.linkRepos as any).mockResolvedValue({
      ok: true,
      linked: { 'acme-api': 'example__acme-api' },
      already: ['acme-render-v2'],
      no_remote: ['acme.example'],
      missing: ['acme-old'],
    })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: /link repositories/i }))

    const report = await screen.findByLabelText('Per-part linking status')
    const rows = within(report).getAllByRole('listitem')
    expect(rows).toHaveLength(4)
    const row = (name: string) => rows.find((item) => within(item).queryByText(name))!
    expect(within(row('acme-api')).getByText('Linked')).toBeInTheDocument()
    expect(within(row('acme-api')).getByText('example__acme-api')).toBeInTheDocument()
    expect(within(row('acme-render-v2')).getByText('Already linked')).toBeInTheDocument()
    expect(within(row('acme.example')).getByText('No GitHub remote')).toBeInTheDocument()
    expect(within(row('acme-old')).getByText('Folder not found')).toBeInTheDocument()

    expect(screen.getByLabelText('GitHub linking summary')).toHaveTextContent('Linked: 1')
    expect(screen.getByLabelText('GitHub linking summary')).toHaveTextContent('Already linked: 1')
    expect(screen.getByLabelText('GitHub linking summary')).toHaveTextContent('No GitHub remote: 1')
    expect(screen.getByLabelText('GitHub linking summary')).toHaveTextContent('Folder not found: 1')
    expect(screen.getByText(/these results do not change Issue desk modes/i)).toBeInTheDocument()
  })

  it('opens the Issue desk without linking repositories or changing desk modes', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [part('a', 'api')] })
    const onOpenDesk = vi.fn()
    render(<PartsPanel projectId="p1" onOpenDesk={onOpenDesk} />)

    const openDesk = await screen.findByRole('button', { name: 'Open Issue desk' })
    expect(openDesk.tagName).toBe('BUTTON')
    openDesk.focus()
    expect(openDesk).toHaveFocus()
    expect(api.linkRepos).not.toHaveBeenCalled()
    expect(api.setDesk).not.toHaveBeenCalled()

    fireEvent.click(openDesk)
    expect(onOpenDesk).toHaveBeenCalledTimes(1)
    expect(api.linkRepos).not.toHaveBeenCalled()
    expect(api.setDesk).not.toHaveBeenCalled()
  })

  it('clears linking results, stale link responses, and the add form when switching projects', async () => {
    let resolveLink!: (value: unknown) => void
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.linkRepos as any).mockResolvedValueOnce({
      ok: true, linked: { api: 'acme__api' }, already: [], no_remote: [], missing: [],
    })
    const { rerender } = render(<PartsPanel projectId="p1" />)
    await openAddForm()
    fireEvent.change(screen.getByPlaceholderText(/name/i), { target: { value: 'draft' } })
    fireEvent.click(screen.getByRole('button', { name: /link repositories/i }))
    expect(await screen.findByLabelText('Per-part linking status')).toBeInTheDocument()

    rerender(<PartsPanel projectId="p2" />)
    expect(screen.queryByLabelText('Per-part linking status')).toBeNull()
    expect(screen.queryByPlaceholderText(/name/i)).toBeNull()

    ;(api.linkRepos as any).mockImplementationOnce(() => new Promise((resolve) => { resolveLink = resolve }))
    fireEvent.click(screen.getByRole('button', { name: /link repositories/i }))
    rerender(<PartsPanel projectId="p3" />)
    await act(async () => {
      resolveLink({ ok: true, linked: { old: 'acme__old' }, already: [], no_remote: [], missing: [] })
      await Promise.resolve()
    })
    expect(screen.queryByLabelText('Per-part linking status')).toBeNull()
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


describe('PartsPanel — folder discovery', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    useParts.setState({ parts: [], selectedId: null, loading: false })
  })
  afterEach(() => { delete (window as unknown as { glyph?: unknown }).glyph })

  const scanned = (over: Record<string, unknown> = {}) => ({
    path: '/srv/backend', relative_path: 'services/backend', name: 'backend',
    already_part: false, name_conflict: false, nested: false, ...over,
  })

  it('scans the project root and shows repository paths and scan errors', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.scanParts as any).mockResolvedValue({
      ok: true, root_dir: '/srv',
      repositories: [scanned(), scanned({ path: '/srv/web', relative_path: 'web', name: 'web', nested: true })],
      errors: [{ path: '/srv/private', message: 'Permission denied' }],
    })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Scan project folders' }))
    expect(await screen.findByText('services/backend')).toBeInTheDocument()
    expect(api.scanParts).toHaveBeenCalledWith('p1')
    expect(screen.getByText('/srv')).toBeInTheDocument()
    expect(screen.getByText('Nested')).toBeInTheDocument()
    expect(screen.getByText(/Permission denied/)).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Include services/backend' })).toBeChecked()
  })

  it('adds only the selected repositories with their edited names and reloads', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.scanParts as any).mockResolvedValue({
      ok: true, root_dir: '/srv', errors: [],
      repositories: [
        scanned(),
        scanned({ path: '/srv/web', relative_path: 'web', name: 'web' }),
      ],
    })
    ;(api.addPart as any).mockResolvedValue({ ok: true, part: part('a', 'api') })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Scan project folders' }))
    await screen.findByText('services/backend')
    fireEvent.click(screen.getByRole('checkbox', { name: 'Include web' }))
    fireEvent.change(screen.getByLabelText('Name for services/backend'), { target: { value: 'api' } })
    fireEvent.click(screen.getByRole('button', { name: /add selected/i }))
    await waitFor(() => expect(api.addPart).toHaveBeenCalledWith('p1', {
      name: 'api', root_dir: '/srv/backend',
    }))
    expect(api.addPart).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(api.getParts).toHaveBeenCalled())
  })

  it('excludes duplicates and unresolved name conflicts but shows every badge', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [part('a', 'backend', { is_default: 1 })] })
    ;(api.scanParts as any).mockResolvedValue({
      ok: true, root_dir: '/srv', errors: [],
      repositories: [
        scanned({ already_part: true }),
        scanned({ path: '/srv/api', relative_path: 'api', name: 'api', name_conflict: true }),
        scanned({ path: '/srv/nested', relative_path: 'nested', name: 'nested', nested: true }),
      ],
    })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Scan project folders' }))
    await screen.findByText('services/backend')
    expect(screen.getByRole('checkbox', { name: 'Include services/backend' })).toBeDisabled()
    expect(screen.getByLabelText('Name for services/backend')).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: 'Include api' })).toBeDisabled()
    expect(screen.getByLabelText('Name for api')).toBeEnabled()
    expect(screen.getByRole('checkbox', { name: 'Include nested' })).toBeEnabled()
    expect(screen.getByText('Already part')).toBeInTheDocument()
    expect(screen.getAllByText('Name conflict').length).toBeGreaterThan(0)
    expect(screen.getByText('Nested')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add selected' })).toBeInTheDocument()
    // Nested repositories stay unchecked by default so submodules/nested clones are opt-in.
    expect(screen.getByRole('checkbox', { name: 'Include nested' })).not.toBeChecked()
    expect(screen.getByText('0 selected')).toBeInTheDocument()

    // A scan-time name conflict can be resolved by editing the suggestion, then explicitly selecting it.
    fireEvent.change(screen.getByLabelText('Name for api'), { target: { value: 'api-v2' } })
    expect(screen.getByRole('checkbox', { name: 'Include api' })).toBeEnabled()
    expect(screen.queryByText('Name conflict')).toBeNull()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Include api' }))
    expect(screen.getByText('1 selected')).toBeInTheDocument()
  })

  it('leaves 3rd-party repos unchecked by default and supports Select all / Select none', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.scanParts as any).mockResolvedValue({
      ok: true, root_dir: '/srv', errors: [],
      repositories: [
        scanned({ path: '/srv/app', relative_path: 'app', name: 'app', remote_slug: 'Interactify/app', ownership: 'owned', recommended: true }),
        scanned({ path: '/srv/lib', relative_path: 'lib', name: 'lib', remote_slug: 'other-org/lib', ownership: 'external', recommended: false }),
      ],
    })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Scan project folders' }))
    await screen.findByText('Interactify/app')
    expect(screen.getByText('other-org/lib')).toBeInTheDocument()
    expect(screen.getByText('3rd-party')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Include app' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Include lib' })).not.toBeChecked()
    expect(screen.getByText('1 selected')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Select all' }))
    expect(screen.getByText('2 selected')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Select none' }))
    expect(screen.getByText('0 selected')).toBeInTheDocument()
  })

  it('reports an individual failed add and continues the other selected adds', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.scanParts as any).mockResolvedValue({
      ok: true, root_dir: '/srv', errors: [],
      repositories: [scanned(), scanned({ path: '/srv/web', relative_path: 'web', name: 'web' })],
    })
    ;(api.addPart as any)
      .mockResolvedValueOnce({ ok: false, error: 'Folder is not a git repository' })
      .mockResolvedValueOnce({ ok: true, part: part('b', 'web') })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Scan project folders' }))
    await screen.findByText('services/backend')
    fireEvent.click(screen.getByRole('button', { name: /add selected/i }))
    expect(await screen.findByText(/Could not add services\/backend: Folder is not a git repository/)).toBeInTheDocument()
    await waitFor(() => expect(api.addPart).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(api.getParts).toHaveBeenCalled())
  })

  it('ignores a scan response from the previous project', async () => {
    let resolveScan!: (value: unknown) => void
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.scanParts as any).mockImplementation(() => new Promise((resolve) => { resolveScan = resolve }))
    const { rerender } = render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Scan project folders' }))
    rerender(<PartsPanel projectId="p2" />)
    await act(async () => {
      resolveScan({ ok: true, root_dir: '/srv', repositories: [scanned()], errors: [] })
      await Promise.resolve()
    })
    expect(screen.queryByLabelText('Discovered repositories')).toBeNull()
    expect(screen.queryByRole('checkbox', { name: 'Include services/backend' })).toBeNull()
  })

  it('explains a missing root and an empty scan', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    ;(api.scanParts as any).mockResolvedValueOnce({
      ok: false, error: 'Project has no root directory', root_dir: '', repositories: [], errors: [],
    })
    const { unmount } = render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Scan project folders' }))
    expect(await screen.findByText('Project has no root directory')).toBeInTheDocument()
    unmount()
    ;(api.scanParts as any).mockResolvedValueOnce({ ok: true, root_dir: '/srv', repositories: [], errors: [] })
    render(<PartsPanel projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Scan project folders' }))
    expect(await screen.findByText('No repositories found under this root.')).toBeInTheDocument()
  })
})
