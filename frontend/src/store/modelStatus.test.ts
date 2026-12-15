import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  api: {
    modelStatus: vi.fn(async () => ({ ready: true, reason: 'ok', base_url: 'http://x/v1', model: 'qwen' })),
  },
}))

import { useModelStatus } from './modelStatus'
import { api } from '../lib/api'

beforeEach(() => {
  useModelStatus.setState({ status: { ready: false, reason: 'no_model', base_url: '', model: '' } })
  ;(api.modelStatus as any).mockClear()
})

describe('model status store', () => {
  it('refresh replaces the status with what the backend reports', async () => {
    await useModelStatus.getState().refresh()
    expect(useModelStatus.getState().status).toEqual({
      ready: true,
      reason: 'ok',
      base_url: 'http://x/v1',
      model: 'qwen',
    })
  })

  it('refresh keeps the previous status when the backend is unreachable', async () => {
    ;(api.modelStatus as any).mockRejectedValueOnce(new Error('network'))
    await useModelStatus.getState().refresh()
    expect(useModelStatus.getState().status.reason).toBe('no_model')
  })
})
