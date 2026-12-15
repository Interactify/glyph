import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({ api: { resolveClarify: vi.fn(async () => {}) } }))

import { useClarify } from './clarify'
import { api } from '../lib/api'

beforeEach(() => useClarify.setState({ pending: [] }))

describe('clarify store', () => {
  it('adds and answers pending clarifies', async () => {
    useClarify.getState().add({ id: 'c1', question: 'Which file?' })
    expect(useClarify.getState().pending).toHaveLength(1)

    await useClarify.getState().answer('c1', 'the main one')
    expect(useClarify.getState().pending).toHaveLength(0)
    expect(api.resolveClarify).toHaveBeenCalledWith('c1', 'the main one')
  })

  it('stores options when provided', () => {
    useClarify.getState().add({ id: 'c2', question: 'Pick one', options: ['A', 'B', 'C'] })
    const item = useClarify.getState().pending.find((p) => p.id === 'c2')
    expect(item?.options).toEqual(['A', 'B', 'C'])
  })

  it('defaults options to [] when not provided', () => {
    useClarify.getState().add({ id: 'c3', question: 'No options' })
    const item = useClarify.getState().pending.find((p) => p.id === 'c3')
    expect(item?.options).toEqual([])
  })
})
