import { describe, it, expect, vi, beforeEach } from 'vitest'
import { api } from '../lib/api'
import { useApprovals } from './approvals'
import { COMPOSER_DEFAULTS, choicesOf, useComposer } from './composer'
import { useSessions } from './sessions'
import { useToasts } from './toasts'

/** The session's own record — the one place approve all and plan mode live (final review I2). */
const rec = () => useSessions.getState().sessions.find((x) => x.id === 's1')!

beforeEach(() => {
  vi.restoreAllMocks()
  useComposer.setState({ ...COMPOSER_DEFAULTS })
  useApprovals.setState({ pending: [] })
  useToasts.setState({ toasts: [] })
  useSessions.setState({ sessions: [{ id: 's1', project_id: 'p1', title: 'T', status: 'idle', pinned: 0 }], selectedId: 's1' })
})

describe('composer store — what the old chips held, now reachable from /, ⌘K and the pill', () => {
  it('approve all: saves through the same endpoint and clears the prompts already waiting', async () => {
    const save = vi.spyOn(api, 'setAutoApprove').mockResolvedValue(undefined)
    const resolve = vi.spyOn(api, 'resolveApproval').mockResolvedValue(undefined as never)
    useApprovals.setState({ pending: [{ id: 'a1', command: 'rm -rf build' }] })
    await useComposer.getState().setAutoApprove('s1', true)
    expect(rec().auto_approve).toBe(1)
    expect(save).toHaveBeenCalledWith('s1', true)
    expect(resolve).toHaveBeenCalledWith('a1', true)
    expect(useApprovals.getState().pending).toEqual([])
  })

  it('approve all off: saves, and approves nothing', async () => {
    useSessions.getState().setFlags('s1', { auto_approve: 1 })
    const save = vi.spyOn(api, 'setAutoApprove').mockResolvedValue(undefined)
    const resolve = vi.spyOn(api, 'resolveApproval').mockResolvedValue(undefined as never)
    useApprovals.setState({ pending: [{ id: 'a1', command: 'rm -rf build' }] })
    await useComposer.getState().setAutoApprove('s1', false)
    expect(rec().auto_approve).toBe(0)
    expect(save).toHaveBeenCalledWith('s1', false)
    expect(resolve).not.toHaveBeenCalled()
  })

  it('plan mode: saves through the same endpoint', async () => {
    const save = vi.spyOn(api, 'setPlanMode').mockResolvedValue(undefined)
    await useComposer.getState().setPlanMode('s1', true)
    expect(rec().plan_mode).toBe(1)
    expect(save).toHaveBeenCalledWith('s1', true)
  })

  it('does nothing without a session, as the chips did', async () => {
    const a = vi.spyOn(api, 'setAutoApprove').mockResolvedValue(undefined)
    const p = vi.spyOn(api, 'setPlanMode').mockResolvedValue(undefined)
    await useComposer.getState().setAutoApprove(null, true)
    await useComposer.getState().setPlanMode(null, true)
    expect(a).not.toHaveBeenCalled()
    expect(p).not.toHaveBeenCalled()
    expect(rec().auto_approve).toBeUndefined()
    expect(rec().plan_mode).toBeUndefined()
  })

  it('follows the Settings default for verify — but only when that default changes', () => {
    const verify = (sid: string) => choicesOf(useComposer.getState(), sid).verify
    useComposer.getState().followVerifyDefault(true)
    expect(verify('s1')).toBe(true)
    useComposer.getState().setVerify('s1', false)
    // the composer mounting again with the same default does not undo the person's choice
    useComposer.getState().followVerifyDefault(true)
    expect(verify('s1')).toBe(false)
    // a changed default is followed, in every session
    useComposer.getState().followVerifyDefault(false)
    useComposer.getState().followVerifyDefault(true)
    expect(verify('s1')).toBe(true)
  })

  it('keeps each session\'s choices apart, and does nothing without a session', () => {
    const c = useComposer.getState()
    c.setEffort('A', 'high')
    c.setDeepResearch('A', true)
    c.setDepth('A', 'hurtig')
    c.setVerify('A', true)
    c.setEffort(null, 'low')
    expect(choicesOf(useComposer.getState(), 'A'))
      .toEqual({ effort: 'high', deepResearch: true, depth: 'hurtig', verify: true })
    expect(choicesOf(useComposer.getState(), 'B'))
      .toEqual({ effort: '', deepResearch: false, depth: 'grundig', verify: false })
    expect(useComposer.getState().bySession).toEqual({ A: expect.any(Object) })
  })

  it('writes the session record only once the server took the switch — a refusal changes nothing and says so', async () => {
    let settle!: () => void
    vi.spyOn(api, 'setAutoApprove').mockImplementation(() => new Promise<void>((r) => { settle = r }))
    const pending = useComposer.getState().setAutoApprove('s1', true)
    expect(rec().auto_approve).toBeUndefined()          // not before the server answered
    settle()
    await pending
    expect(rec().auto_approve).toBe(1)

    vi.spyOn(api, 'setPlanMode').mockRejectedValue(new Error('plan-mode: 500'))
    await useComposer.getState().setPlanMode('s1', true)
    expect(rec().plan_mode).toBeUndefined()
    expect(useToasts.getState().toasts.map((t) => [t.type, t.text])).toEqual([['error', 'Plan mode could not be turned on.']])
  })
})
