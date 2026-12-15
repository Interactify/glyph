import { create } from 'zustand'
import { api, type Component, type ComponentCoverage, type ComponentFinding, type ComponentValidation, type ComponentView, type Contract, type Proposal } from '../lib/api'

type State = {
  components: Component[]
  validation: ComponentValidation
  findings: ComponentFinding[]
  coverage: ComponentCoverage
  // A project of several repositories: every part's map, keyed by part. `components` above stays the
  // `primaryPart` map — the one the add/edit/delete/contract routes act on.
  byPart: Record<string, ComponentView>
  primaryPart: string
  proposals: Proposal[]
  contracts: Record<string, Contract>
  loadedFor: string | null
  loading: boolean
  auditing: boolean
  load: (projectId: string) => Promise<void>
  audit: (projectId: string) => Promise<{ ok: boolean; error?: string }>
  loadContract: (projectId: string, id: string) => Promise<void>
  add: (projectId: string, body: Partial<Component>) => Promise<{ ok: boolean; error?: string }>
  patch: (projectId: string, id: string, body: Partial<Component>) => Promise<{ ok: boolean; error?: string }>
  remove: (projectId: string, id: string) => Promise<{ ok: boolean; error?: string }>
}

const EMPTY_VALIDATION: ComponentValidation = { errors: [], warnings: [], unassigned: [] }

export const useComponents = create<State>((set, get) => ({
  components: [],
  validation: EMPTY_VALIDATION,
  findings: [],
  coverage: {},
  byPart: {},
  primaryPart: '',
  proposals: [],
  contracts: {},
  loadedFor: null,
  loading: false,
  auditing: false,

  async load(projectId) {
    if (get().loadedFor !== projectId) {
      set({ components: [], findings: [], validation: EMPTY_VALIDATION, byPart: {}, primaryPart: '' })
    }
    set({ loading: true })
    try {
      const res = await api.getComponents(projectId)
      apply(set, res, projectId)
      if (res.ok) applyParts(set, res)
    } finally { set({ loading: false }) }
  },
  // Split / merge / violation proposals, each carrying its evidence. Advisory tier by construction,
  // so accepting one is always a human decision — nothing here can auto-run.
  async audit(projectId) {
    set({ auditing: true })
    try {
      const res = await api.auditComponents(projectId)
      if (res.ok) set({ proposals: res.proposals ?? [] })
      return { ok: res.ok, error: res.error }
    } finally { set({ auditing: false }) }
  },
  // What a NEIGHBOUR is handed when it depends on this component — derived from the code, so it
  // cannot drift. Worth seeing: a surface that looks wrong here is a boundary drawn wrong.
  async loadContract(projectId, id) {
    if (get().contracts[id]) return
    const res = await api.getComponentContract(projectId, id)
    if (res.ok && res.contract) set((s) => ({ contracts: { ...s.contracts, [id]: res.contract! } }))
  },
  async add(projectId, body) {
    const res = await api.addComponent(projectId, body)
    apply(set, res, projectId)
    return { ok: res.ok, error: res.error }
  },
  async patch(projectId, id, body) {
    const res = await api.patchComponent(projectId, id, body)
    apply(set, res, projectId)
    return { ok: res.ok, error: res.error }
  },
  async remove(projectId, id) {
    const res = await api.deleteComponent(projectId, id)
    apply(set, res, projectId)
    return { ok: res.ok, error: res.error }
  },
}))

// A rejected write still returns the CURRENT map plus the reason, so the panel shows what is really
// on disk instead of the edit that was refused.
function apply(set: (p: Partial<State>) => void, res: Awaited<ReturnType<typeof api.getComponents>>, projectId: string) {
  // No map in the answer at all is not an empty map — leave the one on screen.
  if (res.components === undefined) return
  set({
    components: res.components,
    validation: res.validation ?? EMPTY_VALIDATION,
    findings: res.findings ?? [],
    coverage: res.coverage ?? {},
    loadedFor: projectId,
  })
}

// Only the list answer describes the whole project; an add/edit/delete answer is the primary
// part's map alone, so it must not clear the other parts from view.
function applyParts(set: (p: Partial<State>) => void, res: Awaited<ReturnType<typeof api.getComponents>>) {
  set({ byPart: res.by_part ?? {}, primaryPart: res.primary_part ?? '' })
}
