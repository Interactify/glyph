import { create } from 'zustand'
import { api, type Cron } from '../lib/api'

type CronsState = {
  projectId: string | null
  crons: Cron[]
  load: (projectId: string) => Promise<void>
  refresh: () => Promise<void>
  create: (taskText: string, intervalSeconds: number) => Promise<void>
  /** A rhythm in the person's own words; the server's reason when it was refused, else ''. */
  createInWords: (taskText: string, words: string, work?: string) => Promise<string>
  runNow: (id: string) => Promise<string>
  toggle: (cron: Cron) => Promise<void>
  remove: (id: string) => Promise<void>
}

export const useCrons = create<CronsState>((set, get) => ({
  projectId: null,
  crons: [],

  load: async (projectId) => {
    const crons = await api.getCrons(projectId)
    set({ projectId, crons })
  },
  refresh: async () => {
    const pid = get().projectId
    if (pid) await get().load(pid)
  },
  create: async (taskText, intervalSeconds) => {
    const pid = get().projectId
    if (!pid) return
    await api.createCron(pid, taskText, intervalSeconds)
    await get().refresh()
  },
  createInWords: async (taskText, words, work = 'task') => {
    const pid = get().projectId
    if (!pid) return 'no project'
    const err = await api.createCronInWords(pid, taskText, words, work)
    await get().refresh()
    return err
  },
  runNow: async (id) => {
    const res = await api.runCronNow(id)
    await get().refresh()
    return res.ok ? '' : (res.error ?? 'not run')
  },
  toggle: async (cron) => {
    await api.setCronEnabled(cron.id, !cron.enabled)
    await get().refresh()
  },
  remove: async (id) => {
    await api.deleteCron(id)
    await get().refresh()
  },
}))
