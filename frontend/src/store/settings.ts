import { create } from 'zustand'
import { api, type LlmSettings, type ModelServer, type Preset } from '../lib/api'
import { KEY_MASK, MODEL_FIELDS, clampParallel, newServerId, serverRows, splitRef } from '../lib/modelServers'
import { useModelStatus } from './modelStatus'
import { useToasts } from './toasts'

type TestResult = { ok: boolean; msg: string }
/** One server's model list, and the address + key (providerKey) it was listed for. */
export type ServerList = { models: string[]; for: string; ok: boolean; msg: string }
type ServerField = 'name' | 'base_url' | 'api_key' | 'api_key_set' | 'parallel'

/** Which provider a model list belongs to. */
export const providerKey = (s: { base_url: string; api_key: string }) => `${s.base_url}\n${s.api_key}`

type SettingsState = {
  settings: LlmSettings
  presets: Preset[]
  models: string[]
  /** The provider (base URL + key) `models` was listed by. The list lives for the whole app, and a
   *  dropdown still offering the PREVIOUS provider's names is how a person picks a model the save then
   *  calls "not available on this provider" — so the dropdown is only shown for the provider it is for. */
  modelsFor: string
  testResult: TestResult | null
  saved: boolean
  /** The settings as last loaded or saved. A section's Save sends this with only its own keys
   *  replaced, because `PUT /api/settings` resets every field the body leaves out. */
  savedSettings: LlmSettings | null
  load: () => Promise<void>
  setField: (key: keyof LlmSettings, value: string | number | boolean | Record<string, string>) => void
  /** Save `keys` (and, with `servers`, the server list and the primary's address and key). Another
   *  section's unsaved edits stay on screen, unsaved. */
  saveSection: (keys: (keyof LlmSettings)[], opts?: { servers?: boolean }) => Promise<void>
  /** Every key whose value on screen differs from the saved one. */
  dirtyKeys: () => (keyof LlmSettings)[]
  /** Everything at once: every section's keys and the servers. */
  save: () => Promise<void>
  testConnection: () => Promise<void>
  refreshModels: () => Promise<void>
  addCategory: () => void
  updateCategory: (index: number, field: 'name' | 'model', value: string) => void
  removeCategory: (index: number) => void
  /** Every server but the primary, by id (the primary's list is `models` above, as it always was). */
  serverModels: Record<string, ServerList>
  /** id → providerKey of each server as last loaded or saved: a row still matching it can be listed
   *  through its own endpoint, which uses the STORED key; any other row is listed by its address. */
  savedServers: Record<string, string>
  addServer: () => void
  updateServer: (index: number, field: ServerField, value: string | number | boolean | null) => void
  /** Index 0 is the primary and is never removed. */
  removeServer: (index: number) => void
  refreshServer: (id: string) => Promise<void>
  /** Immediately persist a per-model parallel slot override (`null` clears back to server default). */
  setModelParallel: (serverId: string, model: string, parallel: number | null) => Promise<{ ok: boolean; error?: string }>
}

/** The rows as the backend wants them: the primary's address and key from the top-level fields. */
const bodyRows = (s: LlmSettings) =>
  serverRows(s).map(({ id, name, base_url, api_key, parallel, model_parallel }) => ({
    id, name, base_url, api_key, parallel,
    ...(model_parallel && Object.keys(model_parallel).length > 0 ? { model_parallel } : {}),
  }))

/** Saved instantly by Appearance (`api.saveAppearance`): a section save carries what is on screen. */
const INSTANT: (keyof LlmSettings)[] = ['ui_theme', 'ui_motion']
/** What the servers section owns besides its listed keys. */
const SERVER_KEYS: (keyof LlmSettings)[] = ['base_url', 'api_key', 'model_servers']
/** Shown by GET, never sent as a choice: they do not make a section dirty. */
const READ_ONLY = new Set<string>(['api_key_set', 'brave_api_key_set', 'model_servers_version',
                                   'learned_context', 'loaded_context', 'effort_levels', 'effort_options', 'presets'])

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null)

const savedSnapshot = (s: LlmSettings) =>
  Object.fromEntries(serverRows(s).map((r) => [r.id, providerKey(r)]))

type Listing = { ok: boolean; models?: string[]; error?: string }

/** One server's models. A server saved as it stands is asked through its own endpoint, by id — the
 *  backend holds its real key. Anything else is asked by address with the key typed here, never with
 *  the mask: the mask is no key, and a stored key belongs to the address it was saved with. */
async function listing(row: ModelServer, savedKey: string | undefined): Promise<Listing> {
  if (savedKey === providerKey(row)) return api.serverModels(row.id)
  if (row.api_key === KEY_MASK) {
    return { ok: false, error: 'Save to list its models — the stored key belongs to the saved address' }
  }
  return api.fetchModels(row.base_url, row.api_key)
}

/** A new row's id follows its name until the first save; every model field naming the old id follows. */
function renamed(settings: LlmSettings, from: string, to: string): Partial<LlmSettings> {
  const move = (ref: string | undefined) => {
    const [sid, model] = splitRef(ref ?? '')
    return sid === from ? `${to}::${model}` : ref
  }
  const out: Record<string, unknown> = {}
  for (const f of MODEL_FIELDS) if (settings[f] !== undefined) out[f] = move(settings[f])
  out.categories = settings.categories.map((c) => ({ ...c, model: move(c.model) ?? '' }))
  return out as Partial<LlmSettings>
}

let inflight: { key: string; p: Promise<void> } | null = null

export const useSettings = create<SettingsState>((set, get) => ({
  settings: { base_url: '', model: '', api_key: '', utility_model: '', execution_model: '', worker_reasoning_effort: '', role_reasoning_effort: {}, decomposition_model: '', verification_model: '', escalation_model: '', categories: [], approve_risky: false, browser_vision: false, stop_containers_on_quit: false, godot_backend: 'both', godot_editor_autorestart: true, searxng_url: 'http://localhost:8888', image_gen_enabled: false, video_gen_enabled: false, workspace: '', model_routing: true, single_model: false, self_improve: true, verify_before_done: false },
  savedSettings: null,
  presets: [],
  models: [],
  modelsFor: '',
  testResult: null,
  saved: false,
  serverModels: {},
  savedServers: {},

  load: async () => {
    const data = await api.getSettings()
    const { presets, ...settings } = data
    set({ settings, presets, savedSettings: settings, savedServers: savedSnapshot(settings) })
    // Every time Settings opens, list what the saved provider offers NOW — not what some provider
    // offered the last time someone pressed Test connection.
    if (settings.base_url) void get().refreshModels()      // not awaited: a slow provider must not hold load
    for (const r of serverRows(settings).slice(1)) if (r.base_url) void get().refreshServer(r.id)
  },

  setField: (key, value) =>
    set((s) => ({
      // A different provider: the list on screen is no longer its list.
      ...((key === 'base_url' || key === 'api_key') && value !== s.settings[key]
          ? { models: [], modelsFor: '' }
          : {}),
      settings: {
        ...s.settings,
        [key]: value,
        // What was learned and loaded describes the PREVIOUS model: not this one's.
        ...(key === 'model' && value !== s.settings.model ? { learned_context: 0, loaded_context: 0 } : {}),
      },
      saved: false,
      testResult: null,
    })),

  saveSection: async (keys, opts = {}) => {
    const servers = !!opts.servers
    const cur = get().settings
    const base = get().savedSettings ?? cur
    const body: Record<string, unknown> = { ...base }
    for (const k of keys) body[k] = cur[k]
    // The primary's address and key are the servers section's; the theme and motion were saved the
    // moment they were picked, and a stale copy in the snapshot must never put them back.
    for (const k of SERVER_KEYS) if (k !== 'model_servers') body[k] = (servers ? cur : base)[k]
    for (const k of INSTANT) body[k] = cur[k]
    // Every save names the server list it was edited from: one changed elsewhere since (the CLI's
    // /servers, another tab) refuses the save rather than having its primary's address put back.
    body.model_servers_version = cur.model_servers_version
    if (servers) body.model_servers = bodyRows(cur)
    // Left out, the backend leaves the servers alone (and keeps the primary at base_url, unchanged).
    else delete body.model_servers
    // Say so when it did NOT save. The tick used to be set before anything was examined, so a
    // request that never landed still read as "✓ Saved" — and a rejected one (server restarting,
    // connection dropped) set no tick and raised no error either.
    let res: Awaited<ReturnType<typeof api.saveSettings>> | null = null
    try {
      res = await api.saveSettings(body as Partial<LlmSettings>)
    } catch {
      res = null
    }
    if (!res?.ok) {
      set({ saved: false })
      useToasts.getState().push(
        // the server's own reason (a 409: the servers changed elsewhere since this page loaded)
        res?.error ? `${res.error}. Nothing was saved.` : 'Settings could not be saved — nothing was changed',
        'error')
      return
    }
    // The list this save wrote: the page's next save is checked against it, not the one it loaded.
    const version = res.model_servers_version
    const wrote: Partial<LlmSettings> = {}
    for (const k of [...keys, ...INSTANT, ...(servers ? SERVER_KEYS : [])]) {
      (wrote as Record<string, unknown>)[k] = cur[k]
    }
    set((s) => ({
      saved: true,
      savedSettings: { ...base, ...wrote, ...(version ? { model_servers_version: version } : {}) },
      ...(servers ? { savedServers: savedSnapshot(cur) } : {}),
      ...(version ? { settings: { ...s.settings, model_servers_version: version } } : {}),
    }))
    if (servers) for (const r of serverRows(cur).slice(1)) if (r.base_url) void get().refreshServer(r.id)
    // Switching provider keeps the model NAMES, which rarely carry over between LM Studio, Ollama and
    // friends. Say so HERE — otherwise the first run dies on a raw provider 400 that names no role.
    for (const w of res?.warnings ?? []) useToasts.getState().push(w, 'error')
    // A warning means the list and the provider disagree — show the provider's list as it is now.
    if (res?.warnings?.length) await get().refreshModels()
    // The "model not ready" banner is a snapshot — re-check it, or it stays up
    // until a full reload even though the user just picked a working model.
    await useModelStatus.getState().refresh()
  },

  dirtyKeys: () => {
    const { settings, savedSettings } = get()
    if (!savedSettings) return []
    const keys = new Set([...Object.keys(settings), ...Object.keys(savedSettings)])
    return [...keys].filter((k) => !READ_ONLY.has(k) && !(INSTANT as string[]).includes(k)
      && !same(k === 'model_servers' ? bodyRows(settings) : (settings as Record<string, unknown>)[k],
               k === 'model_servers' ? bodyRows(savedSettings) : (savedSettings as Record<string, unknown>)[k])
    ) as (keyof LlmSettings)[]
  },

  save: async () => {
    const keys = Object.keys(get().settings).filter((k) => !READ_ONLY.has(k)) as (keyof LlmSettings)[]
    await get().saveSection(keys, { servers: true })
  },

  testConnection: async () => {
    const primary = serverRows(get().settings)[0]
    const key = providerKey(primary)
    const res = await listing(primary, get().savedServers[primary.id])
    // The provider was changed while this was on its way: the answer is for the old one.
    if (providerKey(get().settings) !== key) return
    if (res.ok) {
      set({ models: res.models ?? [], modelsFor: key, testResult: { ok: true, msg: `${res.models?.length ?? 0} modeller fundet` } })
    } else {
      set({ models: [], modelsFor: '', testResult: { ok: false, msg: res.error ?? 'Could not connect' } })
    }
  },

  refreshModels: async () => {
    const primary = serverRows(get().settings)[0]
    if (!primary.base_url) return
    const key = providerKey(primary)
    // One request per provider at a time: every app start and Settings open asks, and a provider that
    // is slow to answer must not collect a queue of identical requests.
    if (inflight?.key === key) return inflight.p
    const p = (async () => {
      try {
        const res = await listing(primary, get().savedServers[primary.id])
        if (providerKey(get().settings) !== key) return
        // Quiet: an unreachable provider leaves the free-text field, and says nothing it was not asked.
        set(res.ok ? { models: res.models ?? [], modelsFor: key } : { models: [], modelsFor: '' })
      } catch {
        /* the Test connection button still reports why */
      } finally {
        if (inflight?.key === key) inflight = null
      }
    })()
    inflight = { key, p }
    return p
  },

  addCategory: () =>
    set((s) => ({
      settings: { ...s.settings, categories: [...s.settings.categories, { name: '', model: '' }] },
      saved: false,
    })),

  updateCategory: (index, field, value) =>
    set((s) => ({
      settings: {
        ...s.settings,
        categories: s.settings.categories.map((c, i) =>
          i === index ? { ...c, [field]: value } : c,
        ),
      },
      saved: false,
    })),

  removeCategory: (index) =>
    set((s) => ({
      settings: { ...s.settings, categories: s.settings.categories.filter((_, i) => i !== index) },
      saved: false,
    })),

  addServer: () =>
    set((s) => {
      const rows = serverRows(s.settings)
      const id = newServerId(rows)
      const row: ModelServer = { id, ui_key: `new-${id}-${Date.now()}`, name: '', base_url: '', api_key: '', parallel: 1 }
      return { settings: { ...s.settings, model_servers: [...rows, row] }, saved: false }
    }),

  updateServer: (index, field, value) => {
    // The primary's address and key are the top-level fields — the path every older client uses.
    if (index === 0 && (field === 'base_url' || field === 'api_key' || field === 'api_key_set')) {
      get().setField(field, value as string | number | boolean)
      return
    }
    set((s) => {
      const rows = serverRows(s.settings)
      const row = rows[index]
      if (!row) return {}
      const next = { ...row, [field]: field === 'parallel' ? clampParallel(Number(value)) : value }
      const fresh = index > 0 && !(row.id in s.savedServers)
      if (field === 'name' && fresh) {
        next.id = newServerId(rows.filter((_, i) => i !== index), String(value))
        if (next.id !== row.id) {
          const { [row.id]: list, ...rest } = s.serverModels
          return {
            settings: {
              ...s.settings,
              ...renamed(s.settings, row.id, next.id),
              model_servers: rows.map((r, i) => (i === index ? next : r)),
            },
            serverModels: list ? { ...rest, [next.id]: list } : rest,
            saved: false,
          }
        }
      }
      // A different address or key is a different server: the list on screen is no longer its list.
      const moved = (field === 'base_url' || field === 'api_key') && value !== row[field]
      const { [row.id]: _dropped, ...kept } = s.serverModels
      return {
        settings: { ...s.settings, model_servers: rows.map((r, i) => (i === index ? next : r)) },
        ...(moved ? { serverModels: kept } : {}),
        saved: false,
      }
    })
  },

  removeServer: (index) => {
    if (index <= 0) return                        // the primary stays: it is what base_url/api_key are
    set((s) => ({
      settings: { ...s.settings, model_servers: serverRows(s.settings).filter((_, i) => i !== index) },
      saved: false,
    }))
  },

  refreshServer: async (id) => {
    const rows = serverRows(get().settings)
    const at = rows.findIndex((r) => r.id === id)
    if (at === 0) return get().refreshModels()
    const row = rows[at]
    if (!row?.base_url) return
    const key = providerKey(row)
    let res: Listing
    try {
      res = await listing(row, get().savedServers[id])
    } catch {
      res = { ok: false, error: 'Could not reach Glyph' }
    }
    const now = serverRows(get().settings).find((r) => r.id === id)
    if (!now || providerKey(now) !== key) return    // edited while this was on its way
    const models = res.ok ? res.models ?? [] : []
    set((s) => ({
      serverModels: {
        ...s.serverModels,
        [id]: { models, for: key, ok: res.ok, msg: res.ok ? `${models.length} models found` : res.error ?? 'Could not connect' },
      },
    }))
  },

  setModelParallel: async (serverId, model, parallel) => {
    const res = await api.setServerModelParallel(serverId, model, parallel)
    if (!res.ok) return { ok: false, error: res.error }
    set((s) => {
      const applyMp = (rows: ModelServer[] | undefined): ModelServer[] | undefined => {
        if (res.model_servers) return res.model_servers
        if (!rows) return rows
        return rows.map((r) =>
          r.id === serverId ? { ...r, model_parallel: res.model_parallel ?? {} } : r,
        )
      }
      const nextSettings: LlmSettings = {
        ...s.settings,
        model_servers: applyMp(s.settings.model_servers),
        ...(res.model_servers_version ? { model_servers_version: res.model_servers_version } : {}),
      }
      const nextSaved: LlmSettings | null = s.savedSettings
        ? {
            ...s.savedSettings,
            model_servers: applyMp(s.savedSettings.model_servers),
            ...(res.model_servers_version ? { model_servers_version: res.model_servers_version } : {}),
          }
        : null
      return { settings: nextSettings, savedSettings: nextSaved }
    })
    return { ok: true }
  },
}))
