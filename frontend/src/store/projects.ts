import { create } from 'zustand'
import { api, type Project } from '../lib/api'
import { confirmAction } from './confirm'
import { useOpenChats } from './openChats'
import { useOverview } from './overview'
import { invalidateSessionLoad, useSessions } from './sessions'

// A projects request can finish after a deletion; keep its response from resurrecting that row.
const deletedProjectIds = new Set<string>()
// Keep this local: several store tests deliberately provide a partial api mock.
const HIDDEN_PROJECT_ID = 'no-project'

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

export const useProjects = create<ProjectsState>((set) => ({
  projects: [],
  selectedId: null,

  load: async () => {
    const projects = (await api.getProjects()).filter((p) => !deletedProjectIds.has(p.id))
    set((s) => ({
      projects,
      // A reload must not preserve a selection for a project the server no longer lists. The
      // hidden No-project selection is different: its chats are real and have no project page.
      selectedId: s.selectedId && (s.selectedId === HIDDEN_PROJECT_ID || projects.some((p) => p.id === s.selectedId))
        ? s.selectedId
        : (projects[0]?.id ?? null),
    }))
  },

  create: async (name, rootDir, opts) => {
    const p = rootDir ? await api.createProject(name, '', rootDir) : await api.createProject(name)
    deletedProjectIds.delete(p.id)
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
    // Do not touch any local state until the server has confirmed the deletion. In particular a
    // 409 means the project is still there and must remain visible with its selection.
    const res = await api.deleteProject(id)
    if (!res.ok) throw new Error(res.error || 'could not delete the project')
    synchronizeDeletedProject(id)
  },
}))

/** Apply a confirmed deletion to every store that can show the project or one of its sessions. */
function synchronizeDeletedProject(id: string) {
  // Invalidate the deleted project's session read; its response may still be in flight. A projects
  // request is filtered by deletedProjectIds when it lands, without disturbing other reloads.
  deletedProjectIds.add(id)
  invalidateSessionLoad(id)
  const remainingOverview = useOverview.getState().projects.filter((p) => p.id !== id)
  useOverview.getState().dropProject(id)
  useOpenChats.getState().dropProject(id)
  useProjects.setState((s) => {
    const projects = s.projects.filter((p) => p.id !== id)
    const remaining = projects.find((p) => p.id !== HIDDEN_PROJECT_ID)
      ?? remainingOverview.find((p) => p.id !== HIDDEN_PROJECT_ID)
    const selectedId = s.selectedId === id || !s.selectedId
      ? (remaining?.id ?? null)
      : s.selectedId
    return { projects, selectedId }
  })

  // The session list normally belongs to the selected project. If the deleted project owned the
  // current session, clear that selection (or choose one from the remaining project) so the chat
  // pane cannot keep rendering a deleted session. App's project effect loads the new project's
  // sessions when the selection changes.
  useSessions.setState((s) => {
    const sessions = s.sessions.filter((x) => x.project_id !== id)
    const selectedProjectId = useProjects.getState().selectedId
    const selectedId = s.selectedId && sessions.some((x) => x.id === s.selectedId)
      ? s.selectedId
      : sessions.find((x) => x.project_id === selectedProjectId)?.id ?? null
    return {
      sessions,
      selectedId,
      renaming: s.renaming && !sessions.some((x) => x.id === s.renaming) ? null : s.renaming,
    }
  })
}

/** Delete a project after the one confirmation every route to it asks (the row's menu, ⌘K). */
export async function askDeleteProject(projectId: string): Promise<void> {
  // Overview can be the only place this project is known (notably when the projects store has not
  // loaded yet). Fetch only when neither store has the row; never silently do nothing in that case.
  let p: { id: string; name: string; session_count?: number } | undefined =
    useProjects.getState().projects.find((x) => x.id === projectId) ??
    useOverview.getState().projects.find((x) => x.id === projectId)
  if (!p) {
    const fetched = await api.getProjects()
    p = fetched.find((x) => x.id === projectId)
  }
  if (!p) throw new Error(`Project "${projectId}" could not be found`)

  if (await confirmAction({
    title: `Delete "${p.name}"?`,
    body: 'The source folder/checkout is kept. Only Glyph project data and knowledge are permanently removed.',
    confirmLabel: 'Delete',
    danger: true,
  })) {
    await useProjects.getState().delete(p.id)
    // This is idempotent, and also covers callers/tests that replace the store's delete method:
    // a confirmed deletion must not leave an Overview-only row or a current session behind.
    synchronizeDeletedProject(p.id)
  }
}
