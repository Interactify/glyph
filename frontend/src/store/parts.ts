import { create } from 'zustand'
import { api, type Part } from '../lib/api'

type State = {
  parts: Part[]
  selectedId: string | null
  loading: boolean
  load: (projectId: string) => Promise<void>
  select: (partId: string | null) => void
  add: (projectId: string, body: Partial<Part>) => Promise<{ ok: boolean; error?: string }>
  remove: (projectId: string, partId: string) => Promise<{ ok: boolean }>
  makeDefault: (projectId: string, partId: string) => Promise<{ ok: boolean }>
}

export const useParts = create<State>((set, get) => ({
  parts: [],
  selectedId: null,
  loading: false,
  async load(projectId) {
    set({ loading: true })
    const res = await api.getParts(projectId)
    const parts = res.parts ?? []
    // an explicit selection survives a reload; otherwise fall to the default part
    const keep = parts.some((p) => p.id === get().selectedId) ? get().selectedId : null
    set({ parts, loading: false, selectedId: keep ?? parts.find((p) => p.is_default)?.id ?? null })
  },
  select(partId) { set({ selectedId: partId }) },
  async add(projectId, body) {
    const res = await api.addPart(projectId, body)
    if (res.ok) await get().load(projectId)
    return { ok: !!res.ok, error: res.error }
  },
  async remove(projectId, partId) {
    const res = await api.deletePart(projectId, partId)
    await get().load(projectId)
    return { ok: !!res.ok }
  },
  async makeDefault(projectId, partId) {
    const res = await api.patchPart(projectId, partId, { is_default: true })
    await get().load(projectId)
    return { ok: !!res.ok }
  },
}))
