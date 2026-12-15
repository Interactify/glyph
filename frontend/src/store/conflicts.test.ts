import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({ api: { resolveBranchConflict: vi.fn() } }))

import { useConflicts } from './conflicts'
import { useToasts } from './toasts'
import { useSessions } from './sessions'
import { api } from '../lib/api'

const card = { id: 'c1', session_id: 's1', delegation_id: 'd1', task: 't', branch: 'glyph/sub/d1', files: ['a.txt'] }

beforeEach(() => {
  useConflicts.setState({ pending: [] })
  useToasts.setState({ toasts: [] })
  useSessions.setState({ selectedId: 's1' } as any)
  vi.mocked(api.resolveBranchConflict).mockReset()
})

describe('branch conflict cards', () => {
  it('the same card raised again (a retry that still conflicts) replaces itself', () => {
    useConflicts.getState().add(card)
    useConflicts.getState().add({ ...card, files: ['a.txt', 'b.txt'] })
    expect(useConflicts.getState().pending).toEqual([{ ...card, files: ['a.txt', 'b.txt'] }])
  })

  it("another session's card is not shown here", () => {
    useConflicts.getState().add({ ...card, session_id: 's2' })
    expect(useConflicts.getState().pending).toEqual([])
  })

  it('a resolved card goes, and its note is said', async () => {
    vi.mocked(api.resolveBranchConflict).mockResolvedValue({ ok: true, resolved: true, note: 'Landed on master: 1 commit(s) abcd1234' })
    useConflicts.getState().add(card)
    await useConflicts.getState().resolve('c1', 'retry')
    expect(useConflicts.getState().pending).toEqual([])
    expect(useToasts.getState().toasts.map((t) => [t.text, t.type])).toEqual([['Landed on master: 1 commit(s) abcd1234', 'success']])
  })

  it('a retry that still conflicts keeps the card with the new files', async () => {
    vi.mocked(api.resolveBranchConflict).mockResolvedValue({ ok: true, resolved: false, files: ['b.txt'], note: 'Still conflicts with earlier work in b.txt.' })
    useConflicts.getState().add(card)
    await useConflicts.getState().resolve('c1', 'retry')
    expect(useConflicts.getState().pending).toEqual([{ ...card, files: ['b.txt'] }])
    expect(useToasts.getState().toasts[0].type).toBe('info')
  })

  it('a refusal the server still holds keeps the card and says why', async () => {
    vi.mocked(api.resolveBranchConflict).mockResolvedValue({ ok: false, kept: true, error: 'Did not land — the checkout has uncommitted changes' })
    useConflicts.getState().add(card)
    await useConflicts.getState().resolve('c1', 'retry')
    expect(useConflicts.getState().pending).toHaveLength(1)
    expect(useToasts.getState().toasts[0]).toMatchObject({ type: 'error' })
  })

  it('a card the server no longer knows goes, and says so', async () => {
    vi.mocked(api.resolveBranchConflict).mockResolvedValue({ ok: false, error: 'that card is no longer known' })
    useConflicts.getState().add(card)
    await useConflicts.getState().resolve('c1', 'keep')
    expect(useConflicts.getState().pending).toEqual([])
    expect(useToasts.getState().toasts[0]).toMatchObject({ type: 'error' })
  })

  it("a refresh's read of the pending prompts shows the cards in it", () => {
    useConflicts.getState().apply('s1', [{ type: 'blocked_task', id: 'b1' }, { type: 'branch_conflict', ...card }])
    expect(useConflicts.getState().pending).toEqual([card])
  })
})

describe('a landing cut short', () => {
  const commands = ['# To put its files back as they were:', 'git checkout abc -- a.txt']

  it('a card read back from the server keeps its commands', () => {
    useConflicts.getState().apply('s1', [{ type: 'branch_conflict', ...card, kind: 'interrupted', commands }])
    expect(useConflicts.getState().pending[0].commands).toEqual(commands)
  })

  it('a retry that still does not land shows what stops it now, and only its own commands', async () => {
    vi.mocked(api.resolveBranchConflict).mockResolvedValue({ ok: true, resolved: false, kind: 'dirty',
      files: ['b.txt'], reason: 'your checkout has uncommitted changes in b.txt' })
    useConflicts.getState().add({ ...card, kind: 'interrupted', commands })
    await useConflicts.getState().resolve('c1', 'retry')
    expect(useConflicts.getState().pending[0]).toMatchObject({ kind: 'dirty', commands: [] })
  })

  it('a retry still refused by the interruption keeps the commands it answers with', async () => {
    vi.mocked(api.resolveBranchConflict).mockResolvedValue({ ok: true, resolved: false, kind: 'interrupted',
      files: ['a.txt'], reason: 'its landing onto master was interrupted part-way', commands })
    useConflicts.getState().add({ ...card, kind: 'interrupted', commands: ['stale'] })
    await useConflicts.getState().resolve('c1', 'retry')
    expect(useConflicts.getState().pending[0]).toMatchObject({ kind: 'interrupted', commands })
  })
})
