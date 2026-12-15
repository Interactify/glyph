import { create } from 'zustand'
import { api, type LivingPlan } from '../lib/api'
import { useSessions } from './sessions'
import { useToasts } from './toasts'

type LivingPlanState = {
  bySession: Record<string, LivingPlan | null>
  loading: Record<string, boolean>
  starting: Record<string, boolean>
  load: (sessionId: string) => Promise<LivingPlan | null>
  setPlan: (sessionId: string, plan: LivingPlan | null) => void
  save: (
    sessionId: string,
    patch: Partial<Pick<LivingPlan, 'goal' | 'out_of_scope' | 'milestones' | 'approved' | 'pause_between_milestones'>>,
  ) => Promise<boolean>
  toggleTask: (sessionId: string, milestoneId: string, taskId: string) => Promise<void>
  togglePause: (sessionId: string) => Promise<void>
  start: (sessionId: string, text?: string) => Promise<boolean>
  remove: (sessionId: string) => Promise<void>
}

export const useLivingPlan = create<LivingPlanState>((set, get) => ({
  bySession: {},
  loading: {},
  starting: {},

  load: async (sessionId) => {
    if (!sessionId || typeof api.getLivingPlan !== 'function') return null
    set((s) => ({ loading: { ...s.loading, [sessionId]: true } }))
    try {
      const res = await api.getLivingPlan(sessionId)
      const plan = res?.ok ? (res.plan ?? null) : null
      set((s) => ({
        bySession: { ...s.bySession, [sessionId]: plan },
        loading: { ...s.loading, [sessionId]: false },
      }))
      return plan
    } catch {
      set((s) => ({ loading: { ...s.loading, [sessionId]: false } }))
      return null
    }
  },

  setPlan: (sessionId, plan) =>
    set((s) => ({ bySession: { ...s.bySession, [sessionId]: plan } })),

  save: async (sessionId, patch) => {
    if (typeof api.saveLivingPlan !== 'function') return false
    const res = await api.saveLivingPlan(sessionId, patch)
    if (!res.ok) {
      useToasts.getState().push(res.error || 'Could not save plan', 'error')
      return false
    }
    if (res.plan) {
      set((s) => ({ bySession: { ...s.bySession, [sessionId]: res.plan! } }))
    }
    return true
  },

  toggleTask: async (sessionId, milestoneId, taskId) => {
    const cur = get().bySession[sessionId]
    if (!cur) return
    const nextMilestones = cur.milestones.map((m) => {
      if (m.id !== milestoneId) return m
      const tasks = m.tasks.map((t) => {
        if (t.id !== taskId) return t
        return { ...t, status: (t.status === 'done' ? 'todo' : 'done') as 'todo' | 'done' }
      })
      return { ...m, tasks }
    })
    await get().save(sessionId, { milestones: nextMilestones })
  },

  togglePause: async (sessionId) => {
    const cur = get().bySession[sessionId]
    if (!cur) return
    await get().save(sessionId, { pause_between_milestones: !cur.pause_between_milestones })
  },

  start: async (sessionId, text) => {
    if (typeof api.startLivingPlan !== 'function') return false
    set((s) => ({ starting: { ...s.starting, [sessionId]: true } }))
    try {
      const cur = get().bySession[sessionId]
      const res = await api.startLivingPlan(sessionId, {
        text,
        pause_between_milestones: cur?.pause_between_milestones,
      })
      if (!res.ok) {
        useToasts.getState().push(res.error || 'Could not start plan', 'error')
        return false
      }
      if (res.plan) {
        set((s) => ({ bySession: { ...s.bySession, [sessionId]: res.plan! } }))
      }
      useSessions.getState().setFlags(sessionId, { plan_mode: 0 })
      return true
    } finally {
      set((s) => ({ starting: { ...s.starting, [sessionId]: false } }))
    }
  },

  remove: async (sessionId) => {
    if (typeof api.deleteLivingPlan !== 'function') return
    await api.deleteLivingPlan(sessionId)
    set((s) => ({ bySession: { ...s.bySession, [sessionId]: null } }))
  },
}))

export function livingPlanProgress(plan: LivingPlan | null | undefined): {
  milestonesDone: number
  milestonesTotal: number
  tasksDone: number
  tasksTotal: number
  allDone: boolean
} {
  if (!plan || plan.milestones.length === 0) {
    return { milestonesDone: 0, milestonesTotal: 0, tasksDone: 0, tasksTotal: 0, allDone: false }
  }
  const milestonesTotal = plan.milestones.length
  const milestonesDone = plan.milestones.filter((m) => m.status === 'done').length
  let tasksTotal = 0
  let tasksDone = 0
  for (const m of plan.milestones) {
    tasksTotal += m.tasks.length
    tasksDone += m.tasks.filter((t) => t.status === 'done' || t.status === 'skipped').length
  }
  return {
    milestonesDone,
    milestonesTotal,
    tasksDone,
    tasksTotal,
    allDone: milestonesTotal > 0 && milestonesDone === milestonesTotal,
  }
}
