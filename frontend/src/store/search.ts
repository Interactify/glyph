import { create } from 'zustand'
import { api, type SearchHit } from '../lib/api'

type SearchState = {
  query: string
  results: SearchHit[]
  setQuery: (q: string) => void
  run: () => Promise<void>
}

export const useSearch = create<SearchState>((set, get) => ({
  query: '',
  results: [],
  setQuery: (q) => set({ query: q }),
  run: async () => {
    const q = get().query.trim()
    if (!q) return set({ results: [] })
    set({ results: await api.search(q) })
  },
}))
