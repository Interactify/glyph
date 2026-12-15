// The request body a Settings save actually puts on the wire — the real api client, with only
// `fetch` stubbed. The store's own tests mock `api.saveSettings`, and a panel test that checks a mocked
// `updateServer` was called is how a field got built whose value never reached the server.
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { useSettings } from './settings'
import { useToasts } from './toasts'

type Call = { url: string; method: string; body: any }
let calls: Call[] = []
let answer: (url: string, method: string) => { status: number; body: unknown } = () => ({ status: 200, body: { ok: true } })

beforeEach(() => {
  calls = []
  answer = () => ({ status: 200, body: { ok: true } })
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    calls.push({ url: String(url), method, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    const { status, body } = answer(String(url), method)
    return { ok: status < 400, status, json: async () => body } as Response
  }))
  useToasts.setState({ toasts: [] } as never)
  useSettings.setState({
    settings: {
      base_url: 'http://localhost:1234/v1', model: 'qwen', api_key: '',
      utility_model: '', execution_model: '', categories: [], approve_risky: false, browser_vision: false,
      godot_backend: 'both', searxng_url: '', model_routing: true, self_improve: true,
      model_servers: [
        { id: 'primary', name: 'Primary', base_url: '', api_key: '', parallel: 1 },
        { id: 'vllm', name: 'vLLM', base_url: 'http://gpu:8000/v1', api_key: '', parallel: 8, kv_pool: 300000 },
      ],
    },
    savedSettings: null,
  } as never)
})

const savedBody = () => calls.find((c) => c.method === 'PUT' && c.url.endsWith('/api/settings'))?.body

describe('a Settings save, on the wire', () => {
  it('sends each row as id, name, address, key and parallel — never a KV pool', async () => {
    // A row loaded from an older server may still carry `kv_pool`: the server owns its cache now.
    useSettings.getState().updateServer(1, 'parallel', 4)
    await useSettings.getState().save()
    const body = savedBody()
    expect(body.model_servers[1]).toEqual({ id: 'vllm', name: 'vLLM', base_url: 'http://gpu:8000/v1',
                                            api_key: '', parallel: 4 })
    expect(body.model_servers[0]).not.toHaveProperty('kv_pool')
  })

  // CLI B3 Minor 6: a page left open while the CLI changed the servers wrote its stale list back.
  it('sends back the server list version it loaded, and says so when the servers changed elsewhere', async () => {
    useSettings.setState((s) => ({ settings: { ...s.settings, model_servers_version: 'v-loaded' } }))
    answer = (url, method) => method === 'PUT' && url.endsWith('/api/settings')
      ? { status: 409, body: { ok: false, error: 'Servers changed elsewhere — reload' } }
      : { status: 200, body: { ok: true } }
    await useSettings.getState().save()
    expect(savedBody().model_servers_version).toBe('v-loaded')
    expect(useSettings.getState().saved).toBe(false)
    const toasts = (useToasts.getState() as any).toasts.map((t: { message?: string; text?: string }) => t.message ?? t.text)
    expect(toasts.join(' ')).toMatch(/Servers changed elsewhere — reload/)
  })

  it('checks its next save against the list it just wrote', async () => {
    useSettings.setState((s) => ({ settings: { ...s.settings, model_servers_version: 'v-loaded' } }))
    answer = (url, method) => method === 'PUT' && url.endsWith('/api/settings')
      ? { status: 200, body: { ok: true, warnings: [], model_servers_version: 'v-written' } }
      : { status: 200, body: { ok: true } }
    await useSettings.getState().save()
    expect(useSettings.getState().settings.model_servers_version).toBe('v-written')
    calls = []
    await useSettings.getState().save()
    expect(savedBody().model_servers_version).toBe('v-written')
  })
})
