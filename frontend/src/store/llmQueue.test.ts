import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useLlmQueue } from './llmQueue'

beforeEach(() => useLlmQueue.setState({ calls: [], speed: {} }))

describe('llmQueue store', () => {
  it('load populates calls from the api', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      json: async () => ({ calls: [{ id: 'a', model: 'qwen', state: 'running', since: 1, elapsed_ms: 500 }] }),
    }) as any))
    await useLlmQueue.getState().load()
    expect(useLlmQueue.getState().calls.length).toBe(1)
    expect(useLlmQueue.getState().calls[0].model).toBe('qwen')
  })

  it('load takes each server\'s writing speed from the api too', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      json: async () => ({ calls: [], speed: { primary: { tok_s: 38.2, ttft_ms: 900, model: 'm', samples: 3, at: 1 } } }),
    }) as any))
    await useLlmQueue.getState().load()
    expect(useLlmQueue.getState().speed.primary.tok_s).toBe(38.2)
  })

  it('a live event replaces the speed, and one without any keeps the last known', () => {
    const sp = { primary: { tok_s: 10, ttft_ms: 100, model: 'm', samples: 1, at: 1 } }
    useLlmQueue.getState().setCalls([], sp)
    expect(useLlmQueue.getState().speed).toEqual(sp)
    useLlmQueue.getState().setCalls([])          // an older server: no speed on the push
    expect(useLlmQueue.getState().speed).toEqual(sp)
  })

  it('setCalls replaces the list from a live event', () => {
    useLlmQueue.getState().setCalls([{ id: 'a', model: 'm1', state: 'running', since: 1, elapsed_ms: 0 }])
    expect(useLlmQueue.getState().calls.length).toBe(1)
    useLlmQueue.getState().setCalls([
      { id: 'b', model: 'm2', state: 'queued', since: 2, elapsed_ms: 0 },
      { id: 'c', model: 'm3', state: 'queued', since: 3, elapsed_ms: 0 },
    ])
    expect(useLlmQueue.getState().calls.map((c) => c.id)).toEqual(['b', 'c'])
  })
})
