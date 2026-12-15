import { create } from 'zustand'
import { api, type GithubRepo, type GithubStatus, type GithubIssue, type GithubPull } from '../lib/api'
import { useProjects } from './projects'

type ReposState = {
  repos: GithubRepo[]
  status: GithubStatus | null
  issues: Record<string, GithubIssue[]>
  pulls: Record<string, GithubPull[]>
  load: () => Promise<void>
  loadStatus: () => Promise<void>
  add: (url: string, defaultBranch: string | null, autonomy: string) => Promise<void>
  remove: (slug: string, purge?: boolean) => Promise<void>
  setAutonomy: (slug: string, level: string) => Promise<void>
  sync: (slug: string) => Promise<{ ok: boolean; branch?: string; pushed?: boolean; push_error?: string; error?: string }>
  setToken: (token: string) => Promise<{ ok: boolean; bot_login: string | null }>
  connectApp: (owner: string, origin: string) => Promise<{ ok: boolean; action?: string; manifest?: Record<string, unknown>; error?: string }>
  connectManual: (owner: string, appId: number, pem: string) => Promise<{ ok: boolean; owner?: string; bot_login?: string; error?: string }>
  disconnectApp: (owner: string) => Promise<{ ok: boolean; manage_url?: string; error?: string }>
  loadIssues: (slug: string) => Promise<void>
  issueAction: (slug: string, number: number, action: string) => Promise<{ session_id?: string; project_id?: string }>
  loadPulls: (slug: string) => Promise<void>
  prAction: (slug: string, number: number, action: string) => Promise<{ session_id?: string; project_id?: string }>
  review: (slug: string) => Promise<{ session_id?: string; project_id?: string }>
}

export const useRepos = create<ReposState>((set, get) => ({
  repos: [],
  status: null,
  issues: {},
  pulls: {},
  load: async () => {
    const repos = await api.getGithubRepos()
    set({ repos: Array.isArray(repos) ? repos : [] })   // an unreachable server must not blank the store
  },
  loadIssues: async (slug) => {
    const r = await api.getRepoIssues(slug)
    if (r.ok && r.issues) set((s) => ({ issues: { ...s.issues, [slug]: r.issues! } }))
  },
  issueAction: async (slug, number, action) => await api.repoIssueAction(slug, number, action),
  loadPulls: async (slug) => {
    const r = await api.getRepoPulls(slug)
    if (r.ok && r.pulls) set((s) => ({ pulls: { ...s.pulls, [slug]: r.pulls! } }))
  },
  prAction: async (slug, number, action) => await api.repoPrAction(slug, number, action),
  review: async (slug) => await api.repoReview(slug),
  loadStatus: async () => set({ status: await api.githubStatus() }),
  add: async (url, defaultBranch, autonomy) => {
    await api.addGithubRepo(url, defaultBranch, autonomy)
    await get().load()
    await useProjects.getState().load()   // the repo now has a project — surface it in the project list
  },
  remove: async (slug, purge = false) => {
    await api.removeGithubRepo(slug, purge)
    await get().load()
    // A purge deletes the repo's project server-side — reload the sidebar or it keeps showing a
    // project that no longer exists.
    if (purge) await useProjects.getState().load()
  },
  setAutonomy: async (slug, level) => { await api.setGithubRepoAutonomy(slug, level); await get().load() },
  sync: async (slug) => { const r = await api.syncGithubRepo(slug); await get().load(); return r },
  setToken: async (token) => { const r = await api.setGithubToken(token); await get().loadStatus(); return r },
  connectApp: async (owner, origin) => await api.githubAppManifest(owner, origin),
  connectManual: async (owner, appId, pem) => { const r = await api.githubAppManual(owner, appId, pem); await get().loadStatus(); return r },
  disconnectApp: async (owner) => { const r = await api.githubAppDisconnect(owner); await get().loadStatus(); return r },
}))
