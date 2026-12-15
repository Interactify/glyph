import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { FolderPickerDialog } from './FolderPickerDialog'
import { api } from '../lib/api'

describe('FolderPickerDialog', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('browses folders, navigates up, and selects the current folder', async () => {
    const list = vi.spyOn(api, 'listFsDirs')
      .mockResolvedValueOnce({
        path: '/Users/alice',
        parent: '/Users',
        home: '/Users/alice',
        dirs: [
          { name: 'projects', path: '/Users/alice/projects' },
          { name: 'web', path: '/Users/alice/web' },
        ],
      })
      .mockResolvedValueOnce({
        path: '/Users/alice/web',
        parent: '/Users/alice',
        home: '/Users/alice',
        dirs: [{ name: 'glyph', path: '/Users/alice/web/glyph' }],
      })

    const onSelect = vi.fn()
    const onClose = vi.fn()
    render(<FolderPickerDialog initialPath="/Users/alice/nonexistent" onSelect={onSelect} onClose={onClose} />)

    await waitFor(() => expect(list).toHaveBeenCalledWith('/Users/alice/nonexistent', { showHidden: false, fallback: true }))
    fireEvent.click(await screen.findByRole('button', { name: 'web' }))
    await waitFor(() => expect(list).toHaveBeenCalledWith('/Users/alice/web', { showHidden: false, fallback: undefined }))

    fireEvent.click(screen.getByRole('button', { name: 'Choose this folder' }))
    expect(onSelect).toHaveBeenCalledWith('/Users/alice/web')
  })

  it('creates a new folder inline, navigates into it, and lets the user choose it', async () => {
    const list = vi.spyOn(api, 'listFsDirs')
      .mockResolvedValueOnce({
        path: '/Users/alice/web',
        parent: '/Users/alice',
        home: '/Users/alice',
        dirs: [],
      })
      .mockResolvedValueOnce({
        path: '/Users/alice/web/brand-new',
        parent: '/Users/alice/web',
        home: '/Users/alice',
        dirs: [],
      })
    const mkdir = vi.spyOn(api, 'createFsDir').mockResolvedValue({
      ok: true, path: '/Users/alice/web/brand-new', name: 'brand-new',
    })

    const onSelect = vi.fn()
    render(<FolderPickerDialog onSelect={onSelect} onClose={() => {}} />)

    await screen.findByText('No subfolders here.')
    fireEvent.click(screen.getByRole('button', { name: /new folder/i }))
    const input = screen.getByLabelText('New folder name')
    fireEvent.change(input, { target: { value: 'brand-new' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    await waitFor(() => expect(mkdir).toHaveBeenCalledWith('/Users/alice/web', 'brand-new'))
    await waitFor(() => expect(list).toHaveBeenCalledWith('/Users/alice/web/brand-new', { showHidden: false, fallback: undefined }))

    fireEvent.click(screen.getByRole('button', { name: 'Choose this folder' }))
    expect(onSelect).toHaveBeenCalledWith('/Users/alice/web/brand-new')
  })

  it('Escape closes inline new-folder input first, then closes the dialog', async () => {
    vi.spyOn(api, 'listFsDirs').mockResolvedValue({
      path: '/Users/alice', parent: '/Users', home: '/Users/alice', dirs: [],
    })
    const onClose = vi.fn()
    render(<FolderPickerDialog onSelect={() => {}} onClose={onClose} />)

    await screen.findByText('No subfolders here.')
    fireEvent.click(screen.getByRole('button', { name: /new folder/i }))
    const input = screen.getByLabelText('New folder name')
    fireEvent.keyDown(input, { key: 'Escape' })
    expect(screen.queryByLabelText('New folder name')).toBeNull()
    expect(onClose).not.toHaveBeenCalled()

    fireEvent.keyDown(screen.getByRole('dialog', { name: 'Choose folder' }), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
