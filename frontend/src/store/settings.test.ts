import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({
  api: {
    getSettings: vi.fn(async () => ({
      base_url: 'http://localhost:11434/v1',
      model: 'qwen',
      api_key: '',
      presets: [{ id: 'lmstudio', name: 'LM Studio', base_url: 'http://localhost:1234/v1' }],
    })),
    saveSettings: vi.fn(async () => ({ ok: true })),   // the real endpoint returns {ok, warnings}
    fetchModels: vi.fn(async () => ({ ok: true, models: ['a', 'b'] })),
    modelStatus: vi.fn(async () => ({ ready: true, reason: 'ok', base_url: 'http://localhost:11434/v1', model: 'qwen' })),
    serverModels: vi.fn(async () => ({ ok: true, models: ['big'] })),
  },
}))

import { useSettings } from './settings'
import { useModelStatus } from './modelStatus'
import { api } from '../lib/api'

beforeEach(() =>
  useSettings.setState({
    settings: { base_url: '', model: '', api_key: '', utility_model: '', execution_model: '', categories: [], approve_risky: false, browser_vision: false, godot_backend: 'both', searxng_url: 'http://localhost:8888', model_routing: true, self_improve: true },
    presets: [],
    models: [],
    modelsFor: '',
    testResult: null,
    saved: false,
    serverModels: {},
    savedServers: {},
  }),
)

describe('settings store', () => {
  it('loads settings and presets', async () => {
    await useSettings.getState().load()
    expect(useSettings.getState().settings.model).toBe('qwen')
    expect(useSettings.getState().presets[0].name).toBe('LM Studio')
  })

  it('testConnection populates models on success', async () => {
    await useSettings.getState().testConnection()
    expect(useSettings.getState().models).toEqual(['a', 'b'])
    expect(useSettings.getState().testResult?.ok).toBe(true)
  })

  it('save re-checks model readiness so a stale "model not ready" banner clears', async () => {
    useModelStatus.setState({ status: { ready: false, reason: 'no_model', base_url: '', model: '' } })
    useSettings.getState().setField('model', 'qwen')
    await useSettings.getState().save()
    expect(useModelStatus.getState().status.ready).toBe(true)
  })

  it('testConnection reports failure', async () => {
    ;(api.fetchModels as any).mockResolvedValueOnce({ ok: false, error: 'refused' })
    await useSettings.getState().testConnection()
    expect(useSettings.getState().testResult?.ok).toBe(false)
    expect(useSettings.getState().testResult?.msg).toBe('refused')
  })

  it('does not claim success when the request never lands', async () => {
    // The reported symptom: a model picked in Settings and saved, with the old one still running.
    // The server's memory AND its database both still held the previous value, so the request never
    // arrived — and `save` set `saved: true` before examining anything, so the panel showed
    // "✓ Saved" regardless. A rejected request (server restarting, connection dropped) was worse
    // still: no tick and no error, so pressing Save did nothing visible at all.
    const { useToasts } = await import('./toasts')
    ;(api.saveSettings as any).mockRejectedValueOnce(new Error('Failed to fetch'))
    const push = vi.spyOn(useToasts.getState(), 'push')
    await useSettings.getState().save()
    expect(useSettings.getState().saved).toBe(false)
    expect(push).toHaveBeenCalledWith(expect.stringMatching(/could not be saved/i), 'error')
  })

  it('does not claim success when the server refuses', async () => {
    const { useToasts } = await import('./toasts')
    ;(api.saveSettings as any).mockResolvedValueOnce({ ok: false })
    const push = vi.spyOn(useToasts.getState(), 'push')
    await useSettings.getState().save()
    expect(useSettings.getState().saved).toBe(false)
    expect(push).toHaveBeenCalledWith(expect.stringMatching(/could not be saved/i), 'error')
  })

  it('confirms a real save, and still surfaces its warnings', async () => {
    const { useToasts } = await import('./toasts')
    ;(api.saveSettings as any).mockResolvedValueOnce({ ok: true, warnings: ['model names rarely carry over'] })
    const push = vi.spyOn(useToasts.getState(), 'push')
    await useSettings.getState().save()
    expect(useSettings.getState().saved).toBe(true)
    expect(push).toHaveBeenCalledWith('model names rarely carry over', 'error')
  })
})

describe('settings — what was learned about a window belongs to one model', () => {
  it('forgets the previous model\'s learned and loaded window when the model changes', () => {
    useSettings.setState({ settings: { ...useSettings.getState().settings, model: 'a',
      learned_context: 8192, loaded_context: 38400 } })
    useSettings.getState().setField('model', 'b')
    expect(useSettings.getState().settings.learned_context).toBe(0)
    expect(useSettings.getState().settings.loaded_context).toBe(0)
  })

  it('keeps them when the model is unchanged', () => {
    useSettings.setState({ settings: { ...useSettings.getState().settings, model: 'a', loaded_context: 38400 } })
    useSettings.getState().setField('approve_risky', true)
    expect(useSettings.getState().settings.loaded_context).toBe(38400)
  })
})

describe('settings — the model list belongs to one provider', () => {
  it('opening Settings lists what the saved provider offers now', async () => {
    // The saved primary is listed through its own endpoint (by id), which holds its real key.
    ;(api.serverModels as any).mockResolvedValueOnce({ ok: true, models: ['qwen', 'qwen-8b'] })
    await useSettings.getState().load()
    expect(api.serverModels).toHaveBeenLastCalledWith('primary')
    await vi.waitFor(() => expect(useSettings.getState().models).toEqual(['qwen', 'qwen-8b']))
    expect(useSettings.getState().modelsFor).toBe('http://localhost:11434/v1\n')
  })

  it('a different base URL or key is a different provider: its old list is dropped', async () => {
    await useSettings.getState().testConnection()
    expect(useSettings.getState().models).toEqual(['a', 'b'])
    useSettings.getState().setField('base_url', 'http://127.0.0.1:8000/v1')
    expect(useSettings.getState().models).toEqual([])
    await useSettings.getState().testConnection()
    useSettings.getState().setField('api_key', 'secret')
    expect(useSettings.getState().models).toEqual([])
  })

  it('an answer for the provider it no longer is does not land', async () => {
    let resolve: (v: unknown) => void = () => {}
    ;(api.fetchModels as any).mockImplementationOnce(() => new Promise((r) => { resolve = r }))
    const pending = useSettings.getState().testConnection()
    useSettings.getState().setField('base_url', 'http://127.0.0.1:8000/v1')
    resolve({ ok: true, models: ['from-the-old-provider'] })
    await pending
    expect(useSettings.getState().models).toEqual([])
  })

  it('a save that warns shows the provider\'s list as it is now', async () => {
    useSettings.setState({ settings: { ...useSettings.getState().settings, base_url: 'http://x/v1' } })
    ;(api.saveSettings as any).mockResolvedValueOnce({ ok: true, warnings: ['Not available on this provider: Main model (old)'] })
    ;(api.serverModels as any).mockResolvedValueOnce({ ok: true, models: ['new'] })   // saved: by id
    await useSettings.getState().save()
    expect(useSettings.getState().models).toEqual(['new'])
  })
})

describe('settings — a slow provider', () => {
  it('does not hold load, and is asked once however often Settings opens', async () => {
    let resolve: (v: unknown) => void = () => {}
    ;(api.serverModels as any).mockClear()
    ;(api.serverModels as any).mockImplementation(() => new Promise((r) => { resolve = r }))
    await useSettings.getState().load()                       // returns although the list has not
    expect(useSettings.getState().settings.model).toBe('qwen')
    await useSettings.getState().load()
    await useSettings.getState().load()
    expect(api.serverModels).toHaveBeenCalledTimes(1)
    resolve({ ok: true, models: ['qwen'] })
    await vi.waitFor(() => expect(useSettings.getState().models).toEqual(['qwen']))
    ;(api.serverModels as any).mockImplementation(async () => ({ ok: true, models: ['big'] }))
  })
})

// Several model servers (Task 2's backend): the first row is the primary, and its address and key
// ARE the top-level base_url/api_key — the ~60 older readers only know those two.
describe('settings — model servers', () => {
  const MASK = '••••••••'
  const withServers = (rows: object[], extra: object = {}) =>
    useSettings.setState({ settings: { ...useSettings.getState().settings, base_url: 'http://localhost:1234/v1',
      api_key: MASK, api_key_set: true, model_servers: rows as never, ...extra } })

  it('adds a server with a unique id and one parallel call', () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 }])
    useSettings.getState().addServer()
    useSettings.getState().addServer()
    const rows = useSettings.getState().settings.model_servers!
    expect(rows.map((r) => r.id)).toEqual(['primary', 'server', 'server-2'])
    expect(rows[1]).toMatchObject({ name: '', base_url: '', api_key: '', parallel: 1 })
    expect(useSettings.getState().saved).toBe(false)
  })

  it('a new server keeps one row key while its id follows the name being typed', () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 }])
    useSettings.getState().addServer()
    const key = useSettings.getState().settings.model_servers![1].ui_key
    expect(key).toBeTruthy()
    useSettings.getState().updateServer(1, 'name', 'M')
    useSettings.getState().updateServer(1, 'name', 'Mac Studio')
    const row = useSettings.getState().settings.model_servers![1]
    expect(row.id).not.toBe('server')            // the id still follows the name…
    expect(row.ui_key).toBe(key)                 // …but the row the screen draws is the same row
  })

  it('adding to a blob that predates servers keeps the primary first', () => {
    useSettings.getState().addServer()
    const rows = useSettings.getState().settings.model_servers!
    expect(rows.map((r) => r.id)).toEqual(['primary', 'server'])
  })

  it('removes a server, but never the primary', () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 },
                 { id: 'mac', name: 'Mac', base_url: 'http://mac:8000/v1', api_key: '', parallel: 4 }])
    useSettings.getState().removeServer(0)
    expect(useSettings.getState().settings.model_servers!.map((r) => r.id)).toEqual(['primary', 'mac'])
    useSettings.getState().removeServer(1)
    expect(useSettings.getState().settings.model_servers!.map((r) => r.id)).toEqual(['primary'])
  })

  it('keeps parallel calls between 1 and 16', () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 }])
    useSettings.getState().updateServer(0, 'parallel', 40)
    expect(useSettings.getState().settings.model_servers![0].parallel).toBe(16)
    useSettings.getState().updateServer(0, 'parallel', 0)
    expect(useSettings.getState().settings.model_servers![0].parallel).toBe(1)
  })

  it('saves the primary row with the top-level address and key, and every other key as it stands', async () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: 'stale', api_key: 'stale', api_key_set: true, parallel: 2 },
                 { id: 'mac', name: 'Mac', base_url: 'http://mac:8000/v1', api_key: MASK, api_key_set: true, parallel: 8 }])
    await useSettings.getState().save()
    const body = (api.saveSettings as any).mock.calls.at(-1)[0]
    expect(body.model_servers).toEqual([
      { id: 'primary', name: 'Primary', base_url: 'http://localhost:1234/v1', api_key: MASK, parallel: 2 },
      { id: 'mac', name: 'Mac', base_url: 'http://mac:8000/v1', api_key: MASK, parallel: 8 },
    ])
  })

  it('lists a saved server through its own endpoint, and a new one by its address', async () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 },
                 { id: 'mac', name: 'Mac', base_url: 'http://mac:8000/v1', api_key: MASK, api_key_set: true, parallel: 8 }])
    useSettings.setState({ savedServers: { mac: 'http://mac:8000/v1\n' + MASK } })
    await useSettings.getState().refreshServer('mac')
    expect(api.serverModels).toHaveBeenCalledWith('mac')
    expect(useSettings.getState().serverModels.mac.models).toEqual(['big'])

    useSettings.getState().addServer()
    useSettings.getState().updateServer(2, 'base_url', 'http://pc:1234/v1')
    ;(api.fetchModels as any).mockClear()
    await useSettings.getState().refreshServer('server')
    expect(api.fetchModels).toHaveBeenCalledWith('http://pc:1234/v1', '')
  })

  it('never lists a configured server by address with its stored key: it asks for a save instead', async () => {
    // A configured server is listed ONLY through its own endpoint, which holds its real key. Once its
    // address is edited that endpoint describes the old address, and the mask is no key at all.
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 },
                 { id: 'mac', name: 'Mac', base_url: 'http://mac:8000/v1', api_key: MASK, api_key_set: true, parallel: 8 }])
    useSettings.setState({ savedServers: { mac: 'http://mac:8000/v1\n' + MASK } })
    useSettings.getState().updateServer(1, 'base_url', 'http://elsewhere:8000/v1')
    ;(api.fetchModels as any).mockClear()
    ;(api.serverModels as any).mockClear()
    await useSettings.getState().refreshServer('mac')
    expect(api.fetchModels).not.toHaveBeenCalled()
    expect(api.serverModels).not.toHaveBeenCalled()
    expect(useSettings.getState().serverModels.mac).toMatchObject({ ok: false, msg: expect.stringMatching(/save/i) })
    // With a key typed in its place there is no stored secret involved: the address is asked directly.
    useSettings.getState().updateServer(1, 'api_key', 'sk-typed')
    await useSettings.getState().refreshServer('mac')
    expect(api.fetchModels).toHaveBeenCalledWith('http://elsewhere:8000/v1', 'sk-typed')
  })

  it('the primary, saved as it stands, is listed through its own endpoint too', async () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 }])
    useSettings.setState({ savedServers: { primary: 'http://localhost:1234/v1\n' + MASK } })
    ;(api.fetchModels as any).mockClear()
    ;(api.serverModels as any).mockResolvedValueOnce({ ok: true, models: ['p1'] })
    await useSettings.getState().refreshModels()
    expect(api.serverModels).toHaveBeenCalledWith('primary')
    expect(api.fetchModels).not.toHaveBeenCalled()
    expect(useSettings.getState().models).toEqual(['p1'])
  })

  it('a new server takes its id from its name until it is saved; a role that named it follows', () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 },
                 { id: 'mac-studio', name: 'Mac Studio', base_url: 'http://mac/v1', api_key: '', parallel: 1 }])
    useSettings.setState({ savedServers: { 'mac-studio': 'http://mac/v1\n' } })
    useSettings.getState().addServer()
    useSettings.getState().setField('execution_model', 'server::glm')
    useSettings.getState().updateServer(2, 'name', 'Mac Studio')          // collides → suffixed
    expect(useSettings.getState().settings.model_servers![2].id).toBe('mac-studio-2')
    expect(useSettings.getState().settings.execution_model).toBe('mac-studio-2::glm')
    // A saved server keeps its id whatever it is called: references in the database name it.
    useSettings.getState().updateServer(1, 'name', 'Big box')
    expect(useSettings.getState().settings.model_servers![1].id).toBe('mac-studio')
  })

  it('a changed address drops that server\'s list', async () => {
    withServers([{ id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 },
                 { id: 'mac', name: 'Mac', base_url: 'http://mac:8000/v1', api_key: '', parallel: 8 }])
    useSettings.setState({ savedServers: { mac: 'http://mac:8000/v1\n' } })
    await useSettings.getState().refreshServer('mac')
    expect(useSettings.getState().serverModels.mac.models).toEqual(['big'])
    useSettings.getState().updateServer(1, 'base_url', 'http://other/v1')
    expect(useSettings.getState().serverModels.mac).toBeUndefined()
  })

  it('opening Settings lists every other server too', async () => {
    ;(api.getSettings as any).mockResolvedValueOnce({
      base_url: 'http://localhost:11434/v1', model: 'qwen', api_key: '', presets: [],
      model_servers: [{ id: 'primary', name: 'Primary', base_url: 'http://localhost:11434/v1', api_key: '', parallel: 1 },
                      { id: 'mac', name: 'Mac', base_url: 'http://mac:8000/v1', api_key: MASK, api_key_set: true, parallel: 8 }],
    })
    ;(api.serverModels as any).mockClear()
    await useSettings.getState().load()
    await vi.waitFor(() => expect(useSettings.getState().serverModels.mac?.models).toEqual(['big']))
    expect(api.serverModels).toHaveBeenCalledWith('mac')
  })
})
