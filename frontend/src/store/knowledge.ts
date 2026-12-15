import { create } from 'zustand'
import { api, API, type ToolInfo } from '../lib/api'

export type ApiSkill = {
  name: string
  description: string
  body: string
  tier: string
  source?: 'builtin' | 'learned'
  enabled?: boolean
  last_used?: string
}
export type Memory = { global: string[]; project: string[] }

type KnowledgeState = {
  projectId: string | null
  skills: ApiSkill[]
  archived: ApiSkill[]
  memory: Memory
  // Whether Glyph uses and saves this project's memory facts (the Settings tab's switch).
  memoryEnabled: boolean
  tools: ToolInfo[]
  load: (projectId: string) => Promise<void>
  loadTools: (projectId: string) => Promise<void>
  refresh: () => Promise<void>
  removeSkill: (name: string, tier: string) => Promise<void>
  removeMemory: (fact: string, tier: string) => Promise<void>
  saveSkill: (skill: ApiSkill) => Promise<void>
  editMemory: (oldFact: string, newFact: string, tier: string) => Promise<void>
  setToolEnabled: (name: string, enabled: boolean) => Promise<void>
  setSkillEnabled: (name: string, enabled: boolean) => Promise<void>
  restoreSkill: (name: string, tier: string) => Promise<void>
  setMemoryEnabled: (enabled: boolean) => Promise<void>
}

const del = (path: string, body: unknown) =>
  fetch(`${API}${path}`, {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })

export const useKnowledge = create<KnowledgeState>((set, get) => ({
  projectId: null,
  skills: [],
  archived: [],
  memory: { global: [], project: [] },
  memoryEnabled: true,
  tools: [],

  load: async (projectId) => {
    const res = await fetch(`${API}/api/knowledge?project_id=${projectId}`)
    const data = await res.json()
    const arch = await api.getArchivedSkills(projectId)
    set({ projectId, skills: data.skills, memory: data.memory, archived: arch.skills ?? [],
          memoryEnabled: data.memory_enabled !== false })
    await get().loadTools(projectId)
  },

  loadTools: async (projectId) => {
    set({ projectId, tools: await api.getTools(projectId) })
  },

  refresh: async () => {
    const pid = get().projectId
    if (pid) await get().load(pid)
  },

  removeSkill: async (name, tier) => {
    await del('/api/skills', { name, tier, project_id: get().projectId })
    await get().refresh()
  },

  removeMemory: async (fact, tier) => {
    await del('/api/memory', { fact, tier, project_id: get().projectId })
    await get().refresh()
  },

  saveSkill: async (skill) => {
    await api.saveSkill({ ...skill, project_id: get().projectId ?? '' })
    await get().refresh()
  },

  editMemory: async (oldFact, newFact, tier) => {
    await api.editMemory(oldFact, newFact, tier, get().projectId ?? '')
    await get().refresh()
  },

  setToolEnabled: async (name, enabled) => {
    set({ tools: get().tools.map((t) => (t.name === name ? { ...t, enabled } : t)) })
    await api.toggleTool(get().projectId ?? '', name, enabled)
  },

  setSkillEnabled: async (name, enabled) => {
    set({ skills: get().skills.map((s) => (s.name === name ? { ...s, enabled } : s)) })
    await api.toggleSkill(get().projectId ?? '', name, enabled)
  },

  restoreSkill: async (name, tier) => {
    await api.restoreSkill(get().projectId ?? '', name, tier)
    await get().refresh()
  },

  setMemoryEnabled: async (enabled) => {
    const pid = get().projectId
    if (!pid) return
    const res = await api.setProjectMemory(pid, enabled)
    set({ memoryEnabled: res.memory_enabled })
  },
}))
