// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

vi.mock('../lib/api', () => ({ api: { resolveBranchConflict: vi.fn(async () => ({ ok: true, resolved: true, note: 'Deleted branch glyph/sub/d1.' })) } }))
vi.mock('../store/confirm', () => ({ confirmAction: vi.fn(async () => false) }))

import { ActionsSection } from './Actions'
import { useConflicts } from '../store/conflicts'
import { usePasswords } from '../store/passwords'
import { useApprovals } from '../store/approvals'
import { useVerify } from '../store/verify'
import { useSessions } from '../store/sessions'
import { api } from '../lib/api'
import { confirmAction } from '../store/confirm'

const card = { id: 'c1', session_id: 's1', delegation_id: 'd1', task: 'Add the login form',
               branch: 'glyph/sub/d1', files: ['src/app.ts', 'README.md'] }

beforeEach(() => {
  vi.mocked(api.resolveBranchConflict).mockClear()
  vi.mocked(confirmAction).mockClear()
  usePasswords.setState({ pending: [] })
  useApprovals.setState({ pending: [] })
  useVerify.setState({ escalations: [] })
  useSessions.setState({ selectedId: 's1' } as any)
  useConflicts.setState({ pending: [card], busy: {} } as any)
})

describe('the branch conflict card', () => {
  it('names the files and the branch, and offers the three options with Keep marked', () => {
    render(<ActionsSection />)
    expect(screen.getByText(/did not land/i)).toBeTruthy()
    expect(screen.getByText('src/app.ts, README.md', { exact: false })).toBeTruthy()
    expect(screen.getByText('glyph/sub/d1', { exact: false })).toBeTruthy()
    const keep = screen.getByRole('button', { name: /keep the branch/i })
    expect(keep.textContent).toMatch(/recommended/i)
    expect(screen.getByRole('button', { name: /try landing it again/i }).textContent).not.toMatch(/recommended/i)
    expect(screen.getByRole('button', { name: /discard it/i }).textContent).not.toMatch(/recommended/i)
  })

  it('Keep answers the card', async () => {
    render(<ActionsSection />)
    fireEvent.click(screen.getByRole('button', { name: /keep the branch/i }))
    await waitFor(() => expect(api.resolveBranchConflict).toHaveBeenCalledWith('c1', 'keep'))
    expect(confirmAction).not.toHaveBeenCalled()
  })

  it('Discard asks to confirm first, and a No sends nothing', async () => {
    render(<ActionsSection />)
    fireEvent.click(screen.getByRole('button', { name: /discard it/i }))
    await waitFor(() => expect(confirmAction).toHaveBeenCalled())
    expect(vi.mocked(confirmAction).mock.calls[0][0]).toMatchObject({ danger: true })
    expect(api.resolveBranchConflict).not.toHaveBeenCalled()
    expect(useConflicts.getState().pending).toHaveLength(1)
  })

  it('Discard confirmed deletes it', async () => {
    vi.mocked(confirmAction).mockResolvedValueOnce(true)
    render(<ActionsSection />)
    fireEvent.click(screen.getByRole('button', { name: /discard it/i }))
    await waitFor(() => expect(api.resolveBranchConflict).toHaveBeenCalledWith('c1', 'discard'))
  })
})

describe('the card for a branch that did not land for another reason', () => {
  it('says the reason it was given, not "conflict"', () => {
    useConflicts.setState({ pending: [{ ...card, kind: 'untracked', files: ['new.txt'],
      reason: 'it would overwrite files in your checkout that git does not track: new.txt' }] } as any)
    render(<ActionsSection />)
    expect(screen.getByText(/would overwrite files in your checkout that git does not track: new.txt/)).toBeTruthy()
    expect(screen.queryByText(/Landing conflict/)).toBeNull()
  })

  it('names the branch a retry lands on (m7), and says nothing of it when unknown', () => {
    useConflicts.setState({ pending: [{ ...card, onto: 'master' }], busy: {} } as any)
    const { unmount } = render(<ActionsSection />)
    expect(screen.getByText(/Trying again lands it on/)).toBeTruthy()
    expect(screen.getByText('master')).toBeTruthy()
    unmount()
    useConflicts.setState({ pending: [card], busy: {} } as any)
    render(<ActionsSection />)
    expect(screen.queryByText(/Trying again lands it on/)).toBeNull()
  })

  it('disables its buttons while an action is on the way', () => {
    useConflicts.setState({ busy: { c1: 'retry' } } as any)
    render(<ActionsSection />)
    expect((screen.getByRole('button', { name: /landing…/i }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole('button', { name: /keep the branch/i }) as HTMLButtonElement).disabled).toBe(true)
  })
})

describe('the card for a landing that was interrupted part-way', () => {
  const commands = ['# The landing of glyph/sub/d1 onto master stopped part-way.', "cd /r",
                    '# To put its files back as they were:', 'git checkout abc -- b.txt',
                    '# Then, to land it after all:', 'git merge --ff-only def']
  const interrupted = { ...card, kind: 'interrupted', files: ['b.txt'], onto: 'master', commands,
                        reason: 'its landing onto master was interrupted part-way: b.txt hold part of it. Glyph will not repair that itself' }

  it('explains it and shows the exact commands, open and copyable — and offers no repair', () => {
    useConflicts.setState({ pending: [interrupted], busy: {} } as any)
    render(<ActionsSection />)
    expect(screen.getByText(/Landing interrupted/)).toBeTruthy()
    expect(screen.getByText(/Glyph will not repair that itself/)).toBeTruthy()
    const block = screen.getByLabelText('Commands to run by hand')
    expect(block.closest('details')).toBeNull()                       // shown, not folded away
    expect(block.textContent).toContain('git checkout abc -- b.txt')
    expect(block.textContent).toContain('git merge --ff-only def')
    expect(screen.getByRole('button', { name: /copy the commands/i })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /finish it/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /leave it/i })).toBeNull()
    expect(screen.getByRole('button', { name: /keep the branch/i })).toBeTruthy()
    expect(screen.getByRole('button', { name: /try landing it again/i })).toBeTruthy()
  })

  it('copies the commands exactly', () => {
    const writeText = vi.fn()
    Object.assign(navigator, { clipboard: { writeText } })
    useConflicts.setState({ pending: [interrupted], busy: {} } as any)
    render(<ActionsSection />)
    fireEvent.click(screen.getByRole('button', { name: /copy the commands/i }))
    expect(writeText).toHaveBeenCalledWith(commands.join('\n'))
  })

  it('an ordinary card blocked by an earlier unfinished landing shows its commands', () => {
    useConflicts.setState({ pending: [{ ...card, kind: 'unfinished', commands,
      reason: 'an earlier landing of glyph/sub/d0 into this checkout was interrupted part-way and is not settled' }], busy: {} } as any)
    render(<ActionsSection />)
    expect(screen.getByLabelText('Commands to run by hand').textContent).toContain('git merge --ff-only def')
    expect(screen.getByRole('button', { name: /keep the branch/i })).toBeTruthy()
  })
})
