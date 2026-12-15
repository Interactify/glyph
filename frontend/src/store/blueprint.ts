import { create } from 'zustand'
import { api } from '../lib/api'
import type { BlueprintNode, PlanRecord } from '../lib/blueprintTree'

type BlueprintState = {
  nodes: BlueprintNode[]
  plan: PlanRecord
  sessionId: string | null
  load: (sessionId: string) => Promise<void>
}

export const useBlueprint = create<BlueprintState>((set, get) => ({
  nodes: [],
  plan: {},
  sessionId: null,
  load: async (sessionId) => {
    const data = await api.getBlueprint(sessionId)
    set({ nodes: data.nodes ?? [], plan: data.plan ?? {}, sessionId })
  },
}))
