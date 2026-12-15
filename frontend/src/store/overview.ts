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
}

type OverviewState = {
  projects: OProject[]
  paused: boolean
  load: () => Promise<void>
}

export const useOverview = create<OverviewState>((set) => ({
  projects: [],
  paused: true,
  load: async () => {
    const since = useWaiting.getState().seq
    const r = await api.getOverview()
    set({ projects: r.projects, paused: r.paused })
    // Who needs you, in every project — the counts the sidebar's project rows show.
    useWaiting.getState().fromOverview(r.projects ?? [], since)
  },
}))
