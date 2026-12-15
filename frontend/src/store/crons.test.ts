import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  api: {
    getCrons: vi.fn(async () => [
      { id: 'c1', project_id: 'p1', task_text: 'backup', interval_seconds: 3600, enabled: 1, next_run: 1 },
    ]),
    createCron: vi.fn(async () => {}),
    setCronEnabled: vi.fn(async () => {}),
    deleteCron: vi.fn(async () => {}),
  },
}))

import { useCrons } from './crons'
import { api } from '../lib/api'

beforeEach(() => useCrons.setState({ projectId: null, crons: [] }))

describe('crons store', () => {
  it('loads crons for a project', async () => {
    await useCrons.getState().load('p1')
    expect(useCrons.getState().projectId).toBe('p1')
    expect(useCrons.getState().crons[0].task_text).toBe('backup')
  })

  it('create posts with interval then refreshes', async () => {
    useCrons.setState({ projectId: 'p1' })
    await useCrons.getState().create('nightly', 3600)
    expect(api.createCron).toHaveBeenCalledWith('p1', 'nightly', 3600)
    expect(api.getCrons).toHaveBeenCalledWith('p1') // refresh
  })
})
