import { describe, expect, it, vi } from 'vitest'
import { createJoiner } from './joinSession'

const snap = { timeline: [], live: {} } as any
const tick = () => new Promise((r) => setTimeout(r, 0))

function deps(over: Partial<any> = {}) {
  const log: string[] = []
  return {
    log,
    d: {
      api: {
        joinSession: vi.fn(async () => snap),
        getTimeline: vi.fn(async () => [{ id: 1 }] as any),
      },
      store: {
        beginJoin: (s: string) => log.push('begin:' + s),
        join: (s: string) => log.push('join:' + s),
        cancelJoin: (s: string) => log.push('cancel:' + s),
        rehydrate: (s: string) => log.push('rehydrate:' + s),
      },
      timeoutMs: 10,
      ...over,
    },
  }
}

describe('joinSession', () => {
  it('begins, then joins with the snapshot', async () => {
    const { d, log } = deps()
    await createJoiner(d as any)('a')
    expect(log).toEqual(['begin:a', 'join:a'])
  })

  it('a hung /live is aborted, the held events released, and the timeline used', async () => {
    const { d, log } = deps({
      api: {
        joinSession: vi.fn((_s: string, signal?: AbortSignal) =>
          new Promise((_, rej) => signal!.addEventListener('abort', () => rej(new Error('aborted'))))),
        getTimeline: vi.fn(async () => []),
      },
    })
    await createJoiner(d as any)('a')
    expect(log).toEqual(['begin:a', 'cancel:a', 'rehydrate:a'])
  })

  it('a rejected /live falls back the same way', async () => {
    const { d, log } = deps({ api: { joinSession: vi.fn(async () => { throw new Error('404') }), getTimeline: vi.fn(async () => []) } })
    await createJoiner(d as any)('a')
    expect(log).toEqual(['begin:a', 'cancel:a', 'rehydrate:a'])
  })

  it('two joins for one session run one after the other', async () => {
    let release!: () => void
    const gate = new Promise<void>((r) => (release = r))
    const { d, log } = deps()
    d.api.joinSession = vi.fn(async () => { await gate; return snap }) as any
    const join = createJoiner(d as any)
    const p1 = join('a')
    const p2 = join('a')
    await tick()
    expect(log).toEqual(['begin:a'])          // the second has not begun
    release()
    await Promise.all([p1, p2])
    expect(log).toEqual(['begin:a', 'join:a', 'begin:a', 'join:a'])
  })

  it('different sessions do not wait for each other', async () => {
    const { d, log } = deps()
    d.api.joinSession = vi.fn(() => new Promise(() => {})) as any
    d.timeoutMs = 1000
    const join = createJoiner(d as any)
    void join('a'); void join('b')
    await tick()
    expect(log).toEqual(['begin:a', 'begin:b'])
  })

  it('a throwing store call does not wedge the session or reject to the caller', async () => {
    const { d, log } = deps()
    const err = vi.spyOn(console, 'error').mockImplementation(() => {})
    d.api.joinSession = vi.fn(async () => { throw new Error('x') }) as any
    let first = true;
    (d.store as any).cancelJoin = (s: string) => { if (first) { first = false; throw new Error('boom') } log.push('cancel:' + s) }
    const join = createJoiner(d as any)
    await expect(join('a')).resolves.toBeUndefined()
    await join('a')
    expect(log.filter((l) => l === 'begin:a')).toHaveLength(2)
    expect(log).toContain('cancel:a')
    err.mockRestore()
  })
})
