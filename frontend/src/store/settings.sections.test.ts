// A section's Save, on the wire. `PUT /api/settings` is not a patch: a field the body leaves out is
// reset to its default. So a section sends the SAVED settings with only its own keys replaced — never
// another section's unsaved edits, and never a stale copy of what was saved instantly elsewhere.
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { useSettings } from './settings'
import { useToasts } from './toasts'

type Call = { url: string; method: string; body: any }
let calls: Call[] = []

const SAVED = {
  base_url: 'http://localhost:1234/v1', model: 'qwen', api_key: '', utility_model: '', execution_model: '',
  categories: [], approve_risky: false, browser_vision: false, godot_backend: 'both', searxng_url: '',
  model_routing: true, self_improve: true, ui_theme: 'tokyo-night', ui_motion: 'full',
  model_servers_version: 'v1',
  model_servers: [{ id: 'primary', name: 'Primary', base_url: 'http://localhost:1234/v1', api_key: '', parallel: 1 }],
}

beforeEach(() => {
  calls = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    calls.push({ url: String(url), method, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    return { ok: true, status: 200, json: async () => ({ ok: true, warnings: [], model_servers_version: 'v2' }) } as Response
  }))
  useToasts.setState({ toasts: [] } as never)
  useSettings.setState({ settings: structuredClone(SAVED), savedSettings: structuredClone(SAVED) } as never)
})

const savedBody = () => calls.find((c) => c.method === 'PUT' && c.url.endsWith('/api/settings'))?.body
const edit = (k: string, v: unknown) => useSettings.getState().setField(k as never, v as never)

describe('a section save', () => {
  it('sends the snapshot plus its own keys', async () => {
    edit('approve_risky', true)          // the agent section
    edit('browser_vision', true)         // the tools section — edited, not saved
    await useSettings.getState().saveSection(['approve_risky'])
    const body = savedBody()
    expect(body.approve_risky).toBe(true)
    expect(body.browser_vision).toBe(false)                                // the SAVED value
    expect(useSettings.getState().settings.browser_vision).toBe(true)    // still edited on screen
    expect(useSettings.getState().dirtyKeys()).toEqual(['browser_vision'])
  })

  it('never reverts the theme that was saved instantly', async () => {
    useSettings.setState((s) => ({ settings: { ...s.settings, ui_theme: 'paper' } }))   // the Appearance path
    edit('approve_risky', true)
    await useSettings.getState().saveSection(['approve_risky'])
    expect(savedBody().ui_theme).toBe('paper')
    expect(useSettings.getState().savedSettings?.ui_theme).toBe('paper')
  })

  it('sends the servers only from the servers section', async () => {
    edit('approve_risky', true)
    await useSettings.getState().saveSection(['approve_risky'])
    expect(savedBody()).not.toHaveProperty('model_servers')
    // ...but every save says which list it was edited from: the primary's address rides along, and a
    // list changed elsewhere (the CLI's /servers, another tab) refuses it instead of being put back.
    expect(savedBody().model_servers_version).toBe('v1')
    calls = []
    edit('model', 'glm')
    await useSettings.getState().saveSection(['model'], { servers: true })
    expect(savedBody().model).toBe('glm')
    expect(savedBody().model_servers).toHaveLength(1)
    expect(savedBody().model_servers_version).toBe('v2')     // what the last save said is stored
    expect(useSettings.getState().savedSettings?.model_servers_version).toBe('v2')
  })

  it("keeps the saved model when another section saves while the model is edited", async () => {
    edit('model', 'glm')
    edit('approve_risky', true)
    await useSettings.getState().saveSection(['approve_risky'])
    expect(savedBody().model).toBe('qwen')
    expect(useSettings.getState().dirtyKeys()).toEqual(['model'])
  })

  it('names what changed', () => {
    expect(useSettings.getState().dirtyKeys()).toEqual([])
    edit('max_steps', 40)
    edit('approve_risky', true)
    expect(useSettings.getState().dirtyKeys().sort()).toEqual(['approve_risky', 'max_steps'])
    edit('approve_risky', false)
    expect(useSettings.getState().dirtyKeys()).toEqual(['max_steps'])
  })

  it('a failed save leaves the snapshot as it was', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 500, json: async () => ({ ok: false }) }) as Response))
    edit('approve_risky', true)
    await useSettings.getState().saveSection(['approve_risky'])
    expect(useSettings.getState().savedSettings?.approve_risky).toBe(false)
    expect(useSettings.getState().dirtyKeys()).toEqual(['approve_risky'])
  })
})
