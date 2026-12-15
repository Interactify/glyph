// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { api } from '../lib/api'
import { SetupCard } from './SetupCard'

const MOCK_SETTINGS = {
  base_url: '',
  model: '',
  api_key: '',
  temperature: 0.1,
  reasoning_effort: '',
  utility_model: '',
  execution_model: '',
  categories: [],
  approve_risky: false,
  browser_vision: false,
  godot_backend: 'both',
  searxng_url: '',
  model_routing: true,
  self_improve: true,
  presets: [],
}

beforeEach(() => {
  vi.restoreAllMocks()
})

describe('SetupCard', () => {
  it('shows loading state on mount', () => {
    vi.spyOn(api, 'detectProviders').mockReturnValue(new Promise(() => {}))
    render(<SetupCard onReady={() => {}} />)
    expect(screen.getByText(/Looking for local model servers/i)).toBeTruthy()
  })

  it('renders detected providers and their models', async () => {
    vi.spyOn(api, 'detectProviders').mockResolvedValue({
      providers: [
        { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434', reachable: true, models: ['qwen2.5-coder:7b', 'llama3.2'] },
      ],
    })
    render(<SetupCard onReady={() => {}} />)
    expect(await screen.findByText('qwen2.5-coder:7b')).toBeTruthy()
    expect(screen.getByText('llama3.2')).toBeTruthy()
    expect(screen.getByText('Ollama')).toBeTruthy()
  })

  it('clicking "Use this" saves settings and calls onReady when model is ready', async () => {
    vi.spyOn(api, 'detectProviders').mockResolvedValue({
      providers: [
        { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434', reachable: true, models: ['qwen2.5-coder:7b'] },
      ],
    })
    const saveSpy = vi.spyOn(api, 'saveSettings').mockResolvedValue({ ok: true })
    vi.spyOn(api, 'getSettings').mockResolvedValue(MOCK_SETTINGS)
    vi.spyOn(api, 'modelStatus').mockResolvedValue({ ready: true, reason: 'ok', base_url: 'http://localhost:11434', model: 'qwen2.5-coder:7b' })
    const onReady = vi.fn()

    render(<SetupCard onReady={onReady} />)

    const btn = await screen.findByRole('button', { name: 'Use this' })
    fireEvent.click(btn)

    await waitFor(() => expect(saveSpy).toHaveBeenCalledWith(expect.objectContaining({ base_url: 'http://localhost:11434', model: 'qwen2.5-coder:7b' })))
    await waitFor(() => expect(onReady).toHaveBeenCalled())
  })

  it('moves the primary server to the provider picked, keeping any other servers', async () => {
    // GET now carries the servers, and a save WITH them decides the primary from its rows — so
    // sending back what GET gave, with only base_url changed, would leave the old address in force.
    vi.spyOn(api, 'detectProviders').mockResolvedValue({
      providers: [
        { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434', reachable: true, models: ['qwen2.5-coder:7b'] },
      ],
    })
    const saveSpy = vi.spyOn(api, 'saveSettings').mockResolvedValue({ ok: true })
    vi.spyOn(api, 'getSettings').mockResolvedValue({
      ...MOCK_SETTINGS, base_url: 'http://localhost:1234/v1',
      model_servers: [
        { id: 'primary', name: 'Primary', base_url: 'http://localhost:1234/v1', api_key: '', parallel: 1 },
        { id: 'mac', name: 'Mac', base_url: 'http://mac:8000/v1', api_key: '••••••••', parallel: 8 },
      ],
    })
    vi.spyOn(api, 'modelStatus').mockResolvedValue({ ready: true, reason: 'ok', base_url: 'http://localhost:11434', model: 'qwen2.5-coder:7b' })
    render(<SetupCard onReady={() => {}} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Use this' }))
    await waitFor(() => expect(saveSpy).toHaveBeenCalled())
    const body = saveSpy.mock.calls[0][0]
    expect(body.model_servers?.[0].base_url ?? body.base_url).toBe('http://localhost:11434')
    expect(body.model_servers?.[1]).toMatchObject({ id: 'mac', api_key: '••••••••' })
  })

  it('shows no-models hint when a reachable provider has no models', async () => {
    vi.spyOn(api, 'detectProviders').mockResolvedValue({
      providers: [
        { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434', reachable: true, models: [] },
      ],
    })
    render(<SetupCard onReady={() => {}} />)
    expect(await screen.findByText(/No models found/i)).toBeTruthy()
    expect(screen.getByText(/ollama pull qwen2\.5-coder:7b/i)).toBeTruthy()
  })

  it('shows no-providers guidance and "Search again" when nothing is reachable', async () => {
    vi.spyOn(api, 'detectProviders').mockResolvedValue({
      providers: [
        { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434', reachable: false, models: [] },
      ],
    })
    const onOpenSettings = vi.fn()
    render(<SetupCard onReady={() => {}} onOpenSettings={onOpenSettings} />)
    expect(await screen.findByText(/Start a local model server/i)).toBeTruthy()
    expect(screen.getByRole('button', { name: /Search again/i })).toBeTruthy()
    expect(screen.getByRole('button', { name: /Open Settings/i })).toBeTruthy()
  })

  it('hides "Open Settings" button when onOpenSettings prop is not provided', async () => {
    vi.spyOn(api, 'detectProviders').mockResolvedValue({
      providers: [
        { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434', reachable: false, models: [] },
      ],
    })
    render(<SetupCard onReady={() => {}} />)
    expect(await screen.findByText(/Start a local model server/i)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Open Settings/i })).toBeNull()
  })

  it('"Search again" re-runs detection', async () => {
    const detectSpy = vi.spyOn(api, 'detectProviders').mockResolvedValue({
      providers: [],
    })
    render(<SetupCard onReady={() => {}} />)

    const searchBtn = await screen.findByRole('button', { name: /Search again/i })
    fireEvent.click(searchBtn)

    await waitFor(() => expect(detectSpy).toHaveBeenCalledTimes(2))
  })

  it('skips unreachable providers and only shows reachable ones', async () => {
    vi.spyOn(api, 'detectProviders').mockResolvedValue({
      providers: [
        { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434', reachable: true, models: ['llama3.2'] },
        { id: 'lmstudio', name: 'LM Studio', base_url: 'http://localhost:1234', reachable: false, models: [] },
      ],
    })
    render(<SetupCard onReady={() => {}} />)
    expect(await screen.findByText('Ollama')).toBeTruthy()
    expect(screen.queryByText('LM Studio')).toBeNull()
  })
})
