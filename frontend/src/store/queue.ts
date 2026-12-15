import { create } from 'zustand'
import { api, type QueueItem } from '../lib/api'

type QueueState = {
  items: QueueItem[]
  paused: boolean
  pauseAfterTask: string[]        // session ids asked to stop at their next task boundary
  load: () => Promise<void>
  setState: (paused: boolean, items: QueueItem[], pauseAfterTask?: string[]) => void
  armPauseAfterTask: (sessionId: string) => Promise<void>
  cancelPauseAfterTask: (sessionId: string) => Promise<void>
  pause: () => Promise<void>
  resume: () => Promise<void>
  move: (sessionId: string, direction: 'up' | 'down') => Promise<void>
  remove: (sessionId: string, itemId?: number) => Promise<void>
}

export const useQueue = create<QueueState>((set) => ({
  items: [],
  pauseAfterTask: [],
  paused: false,   // default running — the queue auto-runs on startup (server is the source of truth)
  load: async () => {
    const q = await api.getQueue()
    set({ items: q.items, paused: q.paused, pauseAfterTask: q.pause_after_task ?? [] })
  },
  setState: (paused, items, pauseAfterTask) =>
    set(pauseAfterTask === undefined ? { paused, items } : { paused, items, pauseAfterTask }),
  armPauseAfterTask: async (sessionId) => { await api.armPauseAfterTask(sessionId) },
  cancelPauseAfterTask: async (sessionId) => { await api.cancelPauseAfterTask(sessionId) },
  pause: async () => { await api.pauseQueue() },
  resume: async () => { await api.resumeQueue() },
  move: async (sessionId, direction) => { await api.moveQueue(sessionId, direction) },
  remove: async (sessionId, itemId) => { await api.removeQueue(sessionId, itemId) },
}))
