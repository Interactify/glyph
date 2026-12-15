import { create } from 'zustand'
import { api } from '../lib/api'
import type { DevPreview, DevService } from '../lib/devenvView'

// `warnings` is a stop that SUCCEEDED and still has something to say — a service whose own
// processes are gone while its declared port is held by somebody else's. It is not a failure (the
// row cleared honestly) but the next start will not get that port, so it must not be dropped here.
type StopWarning = { name: string; port: number; pid: number; warning: string }
type StopResult = { ok: boolean; stopped?: string[]; failed?: { name: string; error: string }[]; error?: string; warnings?: StopWarning[] }
// The start's own services come back to the caller: the README route is only allowed to document a
// run that actually happened, so it must be handed this result rather than a caller's claim.
type StartResult = { ok: boolean; error?: string; services?: DevService[]; alreadyRunning?: boolean; message?: string; preview?: DevPreview }

type State = {
  services: DevService[]
  running: boolean
  error: string | null
  busy: boolean
  // The address the dev server printed on its own Network line. Lives here — not in
  // `DevEnvPanel`'s local state — because the panel unmounts on every tab switch and a
  // component-local `useState` would drop the one link the user asked for (see the LAN-address
  // finding). Session lifetime is the right lifetime: the address is only meaningful while this
  // server process is still running, so it is cleared below whenever the project changes, and
  // not persisted anywhere more durable.
  preview: DevPreview | null
  // Tracks which project `preview` belongs to, purely so `load` can tell "the same project
  // remounted its panel" (keep it) from "a different project was selected" (clear it).
  previewProjectId: string | null
  load: (projectId: string) => Promise<void>
  start: (projectId: string) => Promise<StartResult>
  stop: (projectId: string) => Promise<StopResult>
}

// Both `/devenv` (status) and `/devenv/start` return a *different* slice of a service's shape
// (status has `where`+`state`, start has `state`+`reason`) — neither carries `source`, which the
// backend never sends today. Merge onto whatever we already know so a field one endpoint omits
// doesn't get wiped by the other, and default `source` to 'detected' rather than guess "declared".
// `port`/`url`/`lan_url` cross the API boundary intact too — carry them through rather than
// dropping them; nothing renders them yet, but a store that silently discards fields it was
// given is a trap for the next feature that needs them.
function merge(prior: DevService[], patch: Partial<DevService> & { name: string }): DevService {
  const found = prior.find((p) => p.name === patch.name)
  return {
    name: patch.name,
    where: patch.where ?? found?.where ?? 'host',
    start: patch.start ?? found?.start ?? '',
    source: patch.source ?? found?.source ?? 'detected',
    state: patch.state ?? found?.state,
    reason: patch.reason ?? found?.reason,
    port: patch.port ?? found?.port,
    url: patch.url ?? found?.url,
    lan_url: patch.lan_url ?? found?.lan_url,
  }
}

export const useDevEnv = create<State>((set, get) => ({
  services: [],
  running: false,
  error: null,
  busy: false,
  preview: null,
  previewProjectId: null,
  load: async (projectId) => {
    // A different project than the one `preview` was captured for: drop it, or its LAN link
    // would go on showing under a project whose server may not even be running. Loading the
    // *same* project again (e.g. DevEnvPanel remounting after a tab switch) must NOT clear it —
    // surviving exactly that remount is the point.
    if (get().previewProjectId !== projectId) set({ preview: null, previewProjectId: projectId })
    const r = await api.devenvStatus(projectId)
    const prior = get().services
    set({
      services: (r.services ?? []).map((s) => merge(prior, s)),
      running: r.running ?? false,
      error: r.error ?? null,
    })
  },
  start: async (projectId) => {
    set({ busy: true })
    try {
      const r = await api.devenvStart(projectId)
      if (r.services) {
        set((s) => ({ services: r.services!.map((svc) => merge(s.services, svc)) }))
      }
      if (r.already_running) set({ running: true })
      set({ preview: r.preview ?? null, previewProjectId: projectId })
      return { ok: r.ok, error: r.error, services: r.services,
               alreadyRunning: r.already_running, message: r.message, preview: r.preview }
    } finally { set({ busy: false }) }
  },
  stop: async (projectId) => {
    set({ busy: true })
    try {
      const r = await api.devenvStop(projectId)
      await get().load(projectId)   // reload from source of truth — a failed service is still running
      return r
    } finally { set({ busy: false }) }
  },
}))
