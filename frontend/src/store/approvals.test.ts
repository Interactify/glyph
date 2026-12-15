import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({ api: { resolveApproval: vi.fn(async () => {}) } }))

import { useApprovals } from './approvals'
import { api } from '../lib/api'

beforeEach(() => useApprovals.setState({ pending: [] }))

describe('approvals store', () => {
  it('adds and resolves pending approvals', async () => {
    useApprovals.getState().add({ id: 'a1', command: 'rm -rf x' })
    expect(useApprovals.getState().pending).toHaveLength(1)

    await useApprovals.getState().resolve('a1', true)
    expect(useApprovals.getState().pending).toHaveLength(0)
    expect(api.resolveApproval).toHaveBeenCalledWith('a1', true)
  })
})
