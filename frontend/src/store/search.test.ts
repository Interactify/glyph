import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  api: {
    search: vi.fn(async () => [
      { session_id: 's1', project_id: 'p1', title: 'Deploy', snippet: 'rsync ...' },
    ]),
  },
}))

import { useSearch } from './search'

beforeEach(() => useSearch.setState({ query: '', results: [] }))

describe('search store', () => {
  it('runs a query and stores results', async () => {
    useSearch.getState().setQuery('rsync')
    await useSearch.getState().run()
    expect(useSearch.getState().results[0].title).toBe('Deploy')
  })

  it('empty query yields no results', async () => {
    useSearch.getState().setQuery('   ')
    await useSearch.getState().run()
    expect(useSearch.getState().results).toEqual([])
  })
})
