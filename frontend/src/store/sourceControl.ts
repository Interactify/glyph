import { create } from 'zustand'
import type { SourceControlRepo } from '../lib/api'

// What the status bar's source-control item knows, held where ⌘K can read it too. The item polls
// (SourceControlBar.tsx) and writes the repositories here; the palette lists "Commit changes…",
// "Set aside changes…" and one "Put back …" per set-aside entry from the same list, and every one of
// them does exactly what pressing the item does — opens its popover — never the git action itself.
type SourceControlState = {
  repos: SourceControlRepo[]
  /** The popover. */
  open: boolean
  /** The repository row expanded inside it ('' = none). */
  openRoot: string
  setRepos: (repos: SourceControlRepo[]) => void
  setOpen: (open: boolean) => void
  setOpenRoot: (root: string) => void
  /** Open the popover, with `root`'s row expanded when one is named. */
  show: (root?: string) => void
  /** Bumped by "Review changes": App switches to the Changes tab when it moves. */
  reviewAt: number
  review: () => void
}

export const useSourceControl = create<SourceControlState>((set) => ({
  repos: [],
  open: false,
  openRoot: '',
  // A poll every 15 s answers a new array even when nothing changed, and App subscribes to this list
  // (⌘K's entries): writing it anyway re-rendered the root and every unmemoised child on each tick
  // (final review M10a). An unchanged answer keeps the same state, so nobody is notified.
  setRepos: (repos) => set((s) => (JSON.stringify(s.repos) === JSON.stringify(repos) ? s : { repos })),
  setOpen: (open) => set({ open }),
  setOpenRoot: (openRoot) => set({ openRoot }),
  show: (root) => set((s) => ({ open: true, openRoot: root ?? s.openRoot })),
  reviewAt: 0,
  review: () => set({ open: false, reviewAt: Date.now() }),
}))
