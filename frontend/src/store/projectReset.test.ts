import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({ api: {
  resetProject: vi.fn(async () => ({ ok: true })),
  getProposals: vi.fn(async () => ({ proposals: [], config: {} })),
  getComponents: vi.fn(async () => ({ components: [] })),
  getParts: vi.fn(async () => ({ parts: [] })),
  getArchivedSkills: vi.fn(async () => ({ skills: [] })),
  getTools: vi.fn(async () => []),
  getCrons: vi.fn(async () => []),
  getSessions: vi.fn(async () => []),
  getProcesses: vi.fn(async () => ({ running: [], history: [] })),
  getQueue: vi.fn(async () => ({ items: [], paused: false })),
  getNotifications: vi.fn(async () => ({ items: [], unread: 0 })),
},
// `store/knowledge.ts:2` imports { api, API, type ToolInfo } and touches API at :48. Without this
// key Vitest throws `No "API" export is defined on the "../lib/api" mock` the moment
// useKnowledge.load runs — and Promise.allSettled swallows it, so the test still passes while the
// knowledge reload it claims to prove never happened.
API: 'http://localhost',
}))

import { api } from '../lib/api'
import { useComponents } from './components'
import { useSessions } from './sessions'
import { useInbox } from './inbox'
import { resetProjectLearning } from './projectReset'

// useKnowledge.load talks to the knowledge endpoint through the global fetch, not through lib/api.
const knowledgeBody = { skills: { global: [], project: [] }, memory: { global: [], project: [] } }

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => knowledgeBody })))
})
afterEach(() => vi.unstubAllGlobals())

describe('resetProjectLearning', () => {
  it('re-loads every project-scoped store, because the project id did not change', async () => {
    useSessions.setState({ sessions: [{ id: 'gone' } as never], selectedId: 'gone' })
    const res = await resetProjectLearning('p1')
    expect(res.ok).toBe(true)
    expect(api.resetProject).toHaveBeenCalledWith('p1')
    for (const fn of [api.getComponents, api.getParts, api.getCrons,
                      api.getSessions]) {
      expect(fn).toHaveBeenCalledWith('p1')
    }
    expect(api.getProcesses).toHaveBeenCalled()
    expect(api.getQueue).toHaveBeenCalled()
    expect(api.getNotifications).toHaveBeenCalled()
    // every session in the project is gone, so the selected one cannot survive
    expect(useSessions.getState().selectedId).toBe('')
  })

  it('replaces a stale notification whose Open button points at a deleted session', async () => {
    // `notification` rows are cleared server-side in clear_project_learning, same as `process` and
    // `queue_item` (both of which are already covered above) — useInbox has the identical shape:
    // a global list, loaded once at app mount, reflecting a table the reset deletes rows from.
    useInbox.setState({ items: [{ id: 'stale-notif' } as never], unread: 1 })
    await resetProjectLearning('p1')
    expect(useInbox.getState().items).toEqual([])
    expect(useInbox.getState().unread).toBe(0)
  })

  it('drops the component audit proposals a plain re-load would leave behind', async () => {
    // useComponents.load writes components/validation/findings/coverage and NOTHING else, so the
    // audit proposals — each with a live Split/Merge button — outlive a reset unless cleared here.
    useComponents.setState({
      loadedFor: 'p1', proposals: [{ id: 'stale' } as never], contracts: { c1: {} as never },
    })
    await resetProjectLearning('p1')
    expect(useComponents.getState().proposals).toEqual([])
    expect(useComponents.getState().contracts).toEqual({})
  })

  it('leaves the stores alone when the server refused before changing anything', async () => {
    // A refusal carries no `removed`/`failed` keys at all — the endpoint returns early, before
    // `reset_project_state` runs. That absence is what distinguishes it from the partial below.
    vi.mocked(api.resetProject).mockResolvedValueOnce({ ok: false, error: 'no such project' })
    useComponents.setState({ loadedFor: 'p1', proposals: [{ id: 'still-here' } as never] })
    const res = await resetProjectLearning('p1')
    expect(res.ok).toBe(false)
    expect(api.getComponents).not.toHaveBeenCalled()
    expect(useComponents.getState().proposals).toHaveLength(1)
  })

  it('re-loads the stores on a PARTIAL failure, where the server destroyed the MOST', async () => {
    // `ok: false` with a `failed` list is not "nothing happened": `reset_project_state` clears every
    // DB row BEFORE it touches the directory, so by the time one entry refuses to go, every session,
    // proposal and notification row is already gone. Treating that as a plain failure leaves every
    // panel showing pre-reset data — live Fix and Merge buttons on proposals whose rows no longer
    // exist — which is verbatim what `invalidateProjectStores` exists to prevent. Same rule
    // `devenvStop` states in `lib/api.ts`: a partial is still `ok: false` and must not collapse into
    // a generic failure.
    vi.mocked(api.resetProject).mockResolvedValueOnce({
      ok: false, error: 'could not remove: improve', removed: ['MEMORY.md'], failed: ['improve'],
    })
    useComponents.setState({ loadedFor: 'p1', proposals: [{ id: 'stale' } as never] })
    useSessions.setState({ sessions: [{ id: 'gone' } as never], selectedId: 'gone' })
    const res = await resetProjectLearning('p1')
    expect(res.ok).toBe(false)
    expect(res.failed).toEqual(['improve'])
    expect(api.getComponents).toHaveBeenCalledWith('p1')
    expect(api.getSessions).toHaveBeenCalledWith('p1')
    expect(useSessions.getState().selectedId).toBe('')
  })
})
