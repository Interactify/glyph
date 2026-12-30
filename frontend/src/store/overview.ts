import { create } from 'zustand'
import { api } from '../lib/api'
import { useWaiting } from './needsYou'

/** One session of a project that waits on the person, and how many prompts it has open (C4). */
export type OWaiting = { session_id: string; title: string; count: number }

export type OProject = {
  id: string
  name: string
  running: { session_id: string; title: string; employee_id?: string | null; area_id?: string | null }[]
  queued: number
  needs_you?: OWaiting[]
  root_dir?: string
  session_count?: number
  part_count?: number
}

type OverviewState = {
  projects: OProject[]
  paused: boolean
  load: () => Promise<void>
  dropProject: (id: string) => void
}

// A deletion can happen while the Overview request that populated the card is still in flight.
// Invalidate that request so its stale response cannot bring the deleted card back.
let loadGeneration = 0

export const useOverview = create<OverviewState>((set) => ({
  projects: [],
  paused: true,
  load: async () => {
    const generation = ++loadGeneration
    const since = useWaiting.getState().seq
    const r = await api.getOverview()
    if (generation !== loadGeneration) return
    set({ projects: r.projects, paused: r.paused })
    // Who needs you, in every project — the counts the sidebar's project rows show.
    useWaiting.getState().fromOverview(r.projects ?? [], since)
  },
  dropProject: (id) => {
    loadGeneration += 1
    set((s) => ({ projects: s.projects.filter((p) => p.id !== id) }))
  },
}))
