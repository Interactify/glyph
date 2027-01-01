import { create } from 'zustand'

// Where the person was in the Issue desk tab, per project. Opening a run leaves the tab, so it is kept
// here: coming back shows the same filter and the same unfolded issues, and the next run is one click away.
export type DeskFilter = 'all' | 'now' | 'you' | 'merged' | 'hunt'
export type DeskPage = { page: 'work' | 'settings'; filter: DeskFilter; open: Record<string, boolean>; limit: number }

export const DESK_PAGE: DeskPage = { page: 'work', filter: 'all', open: {}, limit: 100 }

export const useDeskPage = create<{
  pages: Record<string, DeskPage>
  set: (projectId: string, patch: Partial<DeskPage>) => void
}>((set) => ({
  pages: {},
  set: (projectId, patch) => set((s) => ({
    pages: { ...s.pages, [projectId]: { ...(s.pages[projectId] ?? DESK_PAGE), ...patch } },
  })),
}))
