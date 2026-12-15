import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  api: {
    getVars: vi.fn(async () => [{ key: 'TOKEN', value: '', secret: true }]),
    setVar: vi.fn(async () => {}),
    deleteVar: vi.fn(async () => {}),
  },
}))

import { useVars } from './vars'
import { api } from '../lib/api'

beforeEach(() => useVars.setState({ projectId: null, vars: [] }))

describe('vars store', () => {
  it('loads project vars', async () => {
    await useVars.getState().load('p1')
    expect(useVars.getState().vars[0].key).toBe('TOKEN')
    expect(useVars.getState().vars[0].secret).toBe(true)
  })

  it('add calls setVar then refreshes', async () => {
    useVars.setState({ projectId: 'p1' })
    await useVars.getState().add('DB_URL', 'postgres://x', false)
    expect(api.setVar).toHaveBeenCalledWith('p1', 'DB_URL', 'postgres://x', false)
    expect(api.getVars).toHaveBeenCalledWith('p1')
  })
})
