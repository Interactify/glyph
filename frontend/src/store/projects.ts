import { create } from 'zustand'
import { api, type Project } from '../lib/api'
import { confirmAction } from './confirm'
import { useOpenChats } from './openChats'

type ProjectsState = {
  projects: Project[]
  selectedId: string | null
  load: () => Promise<void>
  create: (name: string, rootDir?: string, opts?: { select?: boolean }) => Promise<Project>
  select: (id: string) => void
  setRole: (id: string, role: string) => Promise<void>
  setRoot: (id: string, rootDir: string) => Promise<void>
  setPreviewUrl: (id: string, previewUrl: string) => Promise<void>
  setGoal: (id: string, goal: string) => Promise<void>
  setReasoningEffort: (id: string, value: string) => Promise<void>
  delete: (id: string) => Promise<void>
}

export const useProjects = create<ProjectsState>((set, get) => ({
  projects: [],
  selectedId: null,

  load: async () => {
    const projects = await api.getProjects()
    set((s) => ({
      projects,
      selectedId: s.selectedId ?? (projects[0]?.id ?? null),
    }))
  },

  create: async (name, rootDir, opts) => {
    const p = rootDir ? await api.createProject(name, '', rootDir) : await api.createProject(name)
    set((s) => ({
      projects: [...s.projects, p],
      selectedId: opts?.select === false ? s.selectedId : p.id,
    }))
    return p
  },

  select: (id) => set({ selectedId: id }),

  setRole: async (id, role) => {
    await api.patchProjectRole(id, role)
    set((s) => ({ projects: s.projects.map((p) => (p.id === id ? { ...p, role } : p)) }))
  },

  setRoot: async (id, rootDir) => {
    await api.setProjectRoot(id, rootDir)
    set((s) => ({ projects: s.projects.map((p) => (p.id === id ? { ...p, root_dir: rootDir } : p)) }))
  },

  setPreviewUrl: async (id, previewUrl) => {
    await api.setProjectPreviewUrl(id, previewUrl)
    set((s) => ({ projects: s.projects.map((p) => (p.id === id ? { ...p, preview_url: previewUrl } : p)) }))
  },
  setGoal: async (id, goal) => {
    await api.setProjectGoal(id, goal)
    set((s) => ({ projects: s.projects.map((p) => (p.id === id ? { ...p, goal } : p)) }))
  },

  setReasoningEffort: async (id, value) => {
    await api.setProjectReasoningEffort(id, value)
    set((s) => ({ projects: s.projects.map((p) => (p.id === id ? { ...p, reasoning_effort: value } : p)) }))
  },

  delete: async (id) => {
    const res = await api.deleteProject(id)
    if (!res.ok) throw new Error(res.error || 'could not delete the project')
    set((s) => {
      const projects = s.projects.filter((p) => p.id !== id)
      const selectedId = s.selectedId === id ? (projects[0]?.id ?? null) : s.selectedId
      return { projects, selectedId }
    })
  },
}))

/** Delete a project after the one confirmation every route to it asks (the row's menu, ⌘K). */
export async function askDeleteProject(projectId: string): Promise<void> {
  const p = useProjects.getState().projects.find((x) => x.id === projectId)
  if (!p) return
  if (await confirmAction({
    title: `Delete "${p.name}"?`,
    body: `The project and its ${p.session_count ?? 0} sessions + all knowledge will be permanently removed.`,
    confirmLabel: 'Delete',
    danger: true,
  })) {
    await useProjects.getState().delete(p.id)
    useOpenChats.getState().dropProject(p.id)
  }
}
