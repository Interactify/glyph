// Regression tests for the C2 final review, frontend half: I5 (a busy card), M5 (the order of a
// read of the pending prompts), M8 (a sub-agent's line carries its branch).
import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({ api: { resolveBranchConflict: vi.fn() } }))

import { useConflicts } from './conflicts'
import { useToasts } from './toasts'
import { useSessions } from './sessions'
import { useSessionState } from './sessionState'
import { api } from '../lib/api'

const card = { id: 'c1', session_id: 's1', delegation_id: 'd1', task: 't', branch: 'glyph/sub/d1', files: ['a.txt'] }

beforeEach(() => {
  useConflicts.setState({ pending: [], busy: {}, gone: {}, seen: {}, applied: 0 })
  useToasts.setState({ toasts: [] })
  useSessions.setState({ selectedId: 's1' } as any)
  vi.mocked(api.resolveBranchConflict).mockReset()
})

describe('I5: a card action while a run holds git', () => {
  it('a 409 busy answer keeps the card and says why, as an error', async () => {
    vi.mocked(api.resolveBranchConflict).mockResolvedValue({ ok: false, busy: true, kept: true,
      error: 'Git is busy with another run — try again when it finishes.' })
    useConflicts.getState().add(card)
    await useConflicts.getState().resolve('c1', 'retry')
    expect(useConflicts.getState().pending).toHaveLength(1)
    expect(useToasts.getState().toasts).toEqual([expect.objectContaining({
      type: 'error', text: 'Git is busy with another run — try again when it finishes.' })])
    expect(useConflicts.getState().busy).toEqual({})
  })

  it('shows the card busy while its action is on the way, and a second click sends nothing', async () => {
    let answer: (v: any) => void = () => {}
    vi.mocked(api.resolveBranchConflict).mockReturnValue(new Promise((r) => { answer = r }))
    useConflicts.getState().add(card)
    const first = useConflicts.getState().resolve('c1', 'discard')
    expect(useConflicts.getState().busy).toEqual({ c1: 'discard' })
    await useConflicts.getState().resolve('c1', 'retry')
    expect(api.resolveBranchConflict).toHaveBeenCalledTimes(1)
    answer({ ok: true, resolved: true, note: 'Deleted branch glyph/sub/d1.' })
    await first
    expect(useConflicts.getState().busy).toEqual({})
    expect(useConflicts.getState().pending).toEqual([])
  })

  it('a request that fails outright is caught, said, and leaves the card', async () => {
    vi.mocked(api.resolveBranchConflict).mockRejectedValue(new Error('timeout'))
    useConflicts.getState().add(card)
    await expect(useConflicts.getState().resolve('c1', 'retry')).resolves.toBeUndefined()
    expect(useConflicts.getState().pending).toHaveLength(1)
    expect(useToasts.getState().toasts[0]).toMatchObject({ type: 'error' })
    expect(useConflicts.getState().busy).toEqual({})
  })

  it('a retry that is still blocked keeps the card with what stops it now', async () => {
    vi.mocked(api.resolveBranchConflict).mockResolvedValue({ ok: true, resolved: false, files: ['README'],
      kind: 'dirty', reason: 'your checkout has uncommitted changes in README; commit or stash them, then try again',
      note: 'Still did not land' })
    useConflicts.getState().add(card)
    await useConflicts.getState().resolve('c1', 'retry')
    expect(useConflicts.getState().pending[0]).toMatchObject({ files: ['README'], kind: 'dirty' })
  })
})

describe('M5: a read of the pending prompts in flight', () => {
  it('does not bring back a card answered while it was read', () => {
    useConflicts.getState().add(card)
    const at = useConflicts.getState().mark()
    useConflicts.getState().withdraw('c1')                         // answered meanwhile
    useConflicts.getState().apply('s1', [{ type: 'branch_conflict', ...card }], at)
    expect(useConflicts.getState().pending).toEqual([])
  })

  it('does not drop a card raised while it was read', () => {
    const at = useConflicts.getState().mark()
    useConflicts.getState().add(card)                              // raised meanwhile
    useConflicts.getState().apply('s1', [], at)
    expect(useConflicts.getState().pending).toEqual([card])
  })

  it('an older read never speaks over a newer one', () => {
    const older = useConflicts.getState().mark()
    const newer = useConflicts.getState().mark()
    useConflicts.getState().apply('s1', [{ type: 'branch_conflict', ...card }], newer)
    useConflicts.getState().apply('s1', [], older)
    expect(useConflicts.getState().pending.map((c) => c.id)).toEqual(['c1'])
  })
})

describe('M8: the branch a sub-agent worked on', () => {
  it('is on its line, live and after a reload', () => {
    const SID = 'm8'
    useSessionState.getState().handleEvent({ type: 'delegation_started', id: 'd1', employee: '', role: '',
      task: 'write a', parent_delegation_id: null, branch: 'glyph/sub/d1', session_id: SID } as any)
    const live = useSessionState.getState().slices[SID]?.messages.find((m) => m.refId === 'd1')
    expect(live?.branch).toBe('glyph/sub/d1')
    useSessionState.getState().rehydrate('m8-reload', [{ kind: 'delegation', id: 'd2', task: 'write b', status: 'error',
      branch: 'glyph/sub/d2', result: 'Did not land' } as any])
    const again = useSessionState.getState().slices['m8-reload']?.messages.find((m) => m.refId === 'd2')
    expect(again?.branch).toBe('glyph/sub/d2')
  })
})

describe('m7: a card read back from the server keeps the branch it lands on', () => {
  it('carries onto through a read of the pending prompts', () => {
    useConflicts.getState().apply('s1', [{ type: 'branch_conflict', ...card, onto: 'master' }])
    expect(useConflicts.getState().pending[0]).toMatchObject({ onto: 'master' })
  })
})
