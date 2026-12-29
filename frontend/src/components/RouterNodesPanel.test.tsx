// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RouterNodesPanel } from './RouterNodesPanel'
import { SessionModelPicker, SessionWorkerPicker } from './SessionModelPicker'
import { TopBar } from './TopBar'
import { api, type ChatModels, type LlmSettings, type RouterStatus } from '../lib/api'
import { resetChatModelsLoad, useChatModels } from '../lib/sessionModel'
import { resetRouterStatusStore, useRouterStatus } from '../store/routerStatus'
import { useSessions } from '../store/sessions'
import { useSettings } from '../store/settings'
import { useModelStatus } from '../store/modelStatus'
import { useProjects } from '../store/projects'
import { useLlmQueue } from '../store/llmQueue'
import { useToasts } from '../store/toasts'

// Arbitrary generic node names to ensure zero hardcoding.
const ROUTER_STATUS: RouterStatus = {
  server_id: 'slip',
  supported: true,
  reachable: true,
  nodes: {
    'node-north': { name: 'node-north', held_gb: 52, capacity_gb: 120, mem_available_gb: 68 },
    'node-south': { name: 'node-south', held_gb: 0, capacity_gb: 120, mem_available_gb: 120 },
  },
  models: [
    {
      id: 'GLM-5.3-Flash-2.5bpw',
      state: 'ready',
      nodes: ['node-north'],
      mem_gb: 52,
      placements: [
        { nodes: ['node-north'], mem_gb: 52 },
        { nodes: ['node-south'], mem_gb: 52 },
      ],
    },
    {
      id: 'Qwen4-35B-A3B',
      state: 'stopped',
      nodes: [],
      mem_gb: 22,
      placements: [
        { nodes: ['node-north'], mem_gb: 22 },
        { nodes: ['node-south'], mem_gb: 22 },
      ],
    },
    {
      id: 'Big-2Node',
      state: 'stopped',
      nodes: [],
      mem_gb: 180,
      placements: [
        { nodes: ['node-north', 'node-south'], mem_gb: 180 },
      ],
    },
  ],
}

const CHAT_LISTING: ChatModels = {
  servers: [
    {
      id: 'slip',
      name: 'Slipstream',
      reachable: true,
      models: [
        {
          id: 'GLM-5.3-Flash-2.5bpw',
          ref: 'slip::GLM-5.3-Flash-2.5bpw',
          status: 'ready',
          context: 131072,
          concurrent_with_video: true,
          nodes: ['node-north'],
          placements: [
            { nodes: ['node-north'], mem_gb: 52 },
            { nodes: ['node-south'], mem_gb: 52 },
          ],
        },
        {
          id: 'Qwen4-35B-A3B',
          ref: 'slip::Qwen4-35B-A3B',
          status: 'stopped',
          context: 131072,
          concurrent_with_video: true,
          nodes: [],
          placements: [
            { nodes: ['node-north'], mem_gb: 22 },
            { nodes: ['node-south'], mem_gb: 22 },
          ],
        },
        {
          id: 'Big-2Node',
          ref: 'slip::Big-2Node',
          status: 'stopped',
          context: 262144,
          concurrent_with_video: false,
          nodes: [],
          placements: [{ nodes: ['node-north', 'node-south'], mem_gb: 180 }],
        },
      ],
    },
  ],
  follow: { ref: 'slip::GLM-5.3-Flash-2.5bpw' },
  follow_worker: { ref: 'slip::Qwen4-35B-A3B' },
}

beforeEach(() => {
  vi.restoreAllMocks()
  resetRouterStatusStore()
  resetChatModelsLoad()
  useChatModels.setState({ listing: CHAT_LISTING, fromNext: {} })
  useToasts.setState({ toasts: [] })
  useSessions.setState({
    sessions: [{
      id: 's1',
      project_id: 'p1',
      title: 'Chat',
      status: 'idle',
      pinned: 0,
      model: '',
      worker_model: '',
    }],
    selectedId: 's1',
  })
  useProjects.setState({ projects: [{ id: 'p1', name: 'proj', role: '' } as any], selectedId: 'p1' })
  useLlmQueue.setState({ calls: [], speed: {} })
  useModelStatus.setState({ status: { ready: true, reason: 'ok', base_url: '', model: 'GLM-5.3-Flash-2.5bpw' } })
  useSettings.setState({
    settings: {
      ...useSettings.getState().settings,
      base_url: 'http://router:8080/v1',
      model: 'GLM-5.3-Flash-2.5bpw',
      execution_model: 'Qwen4-35B-A3B',
      model_servers: [{ id: 'slip', name: 'Slipstream', base_url: 'http://router:8080/v1', api_key: '', parallel: 2 }],
    } as LlmSettings,
  })
  vi.spyOn(api, 'chatModels').mockResolvedValue(CHAT_LISTING)
  vi.spyOn(api, 'routerStatus').mockResolvedValue(ROUTER_STATUS)
})

afterEach(() => cleanup())

describe('RouterNodesPanel', () => {
  it('renders arbitrary node names, memory bars, placements, and load/unload controls', async () => {
    useRouterStatus.setState({ byServer: { slip: ROUTER_STATUS } })
    const loadSpy = vi.spyOn(api, 'routerLoad').mockResolvedValue({ ok: true, router: ROUTER_STATUS })
    const unloadSpy = vi.spyOn(api, 'routerUnload').mockResolvedValue({ ok: true, router: ROUTER_STATUS })

    render(<RouterNodesPanel serverId="slip" serverName="Slipstream" />)

    // Generic nodes rendered with memory info
    const north = screen.getByTestId('router-node-node-north')
    const south = screen.getByTestId('router-node-node-south')
    expect(north.textContent).toContain('52 GB / 120 GB')
    expect(north.textContent).toContain('GLM-5.3-Flash-2.5bpw')
    expect(south.textContent).toContain('idle')

    // Multi-placement 1-node model offers both node buttons
    const qwenRow = screen.getByTestId('router-model-Qwen4-35B-A3B')
    fireEvent.click(within(qwenRow).getByRole('button', { name: 'node-south' }))
    await waitFor(() => expect(loadSpy).toHaveBeenCalledWith('slip', 'Qwen4-35B-A3B', ['node-south']))

    // Single-placement 2-node model shows Load (node-north + node-south)
    const bigRow = screen.getByTestId('router-model-Big-2Node')
    fireEvent.click(within(bigRow).getByRole('button', { name: 'Load (node-north + node-south)' }))
    await waitFor(() => expect(loadSpy).toHaveBeenCalledWith('slip', 'Big-2Node', ['node-north', 'node-south']))

    // Loaded model offers Unload
    const glmRow = screen.getByTestId('router-model-GLM-5.3-Flash-2.5bpw')
    fireEvent.click(within(glmRow).getByRole('button', { name: 'Unload' }))
    await waitFor(() => expect(unloadSpy).toHaveBeenCalledWith('slip', 'GLM-5.3-Flash-2.5bpw'))
  })

  it('displays 400 invalid placement errors cleanly', async () => {
    useRouterStatus.setState({ byServer: { slip: ROUTER_STATUS } })
    vi.spyOn(api, 'routerLoad').mockResolvedValue({ ok: false, error: 'placement not valid for model' })

    render(<RouterNodesPanel serverId="slip" />)
    const qwenRow = screen.getByTestId('router-model-Qwen4-35B-A3B')
    fireEvent.click(within(qwenRow).getByRole('button', { name: 'node-north' }))

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('placement not valid for model'))
  })

  it('renders nothing for non-Slipstream servers', () => {
    useRouterStatus.setState({ byServer: { ollama: { supported: false, reachable: true, nodes: {}, models: [] } } })
    const { container } = render(<RouterNodesPanel serverId="ollama" />)
    expect(container.firstChild).toBeNull()
  })

  it('lets user configure per-model parallel slots and shows per-model live load & speed', async () => {
    useRouterStatus.setState({ byServer: { slip: ROUTER_STATUS } })
    useSettings.setState({
      settings: {
        ...useSettings.getState().settings,
        model_servers: [{
          id: 'slip', name: 'Slipstream', base_url: 'http://router:8080/v1', api_key: '', parallel: 4,
          model_parallel: { 'Qwen4-35B-A3B': 8 },
        }],
      },
    })
    useLlmQueue.setState({
      calls: [{ id: 'c1', model: 'GLM-5.3-Flash-2.5bpw', state: 'running', since: 1, elapsed_ms: 500, server: 'slip' }],
      speed: {
        slip: {
          tok_s: 36, ttft_ms: 400, model: 'GLM-5.3-Flash-2.5bpw', samples: 2, at: 1000,
          models: {
            'GLM-5.3-Flash-2.5bpw': { tok_s: 36, ttft_ms: 400, model: 'GLM-5.3-Flash-2.5bpw', samples: 2, at: 1000, streams: 1 },
          },
        },
      },
    })
    const patchSpy = vi.spyOn(api, 'setServerModelParallel').mockResolvedValue({
      ok: true,
      model_parallel: { 'Qwen4-35B-A3B': 6 },
      model_servers: [{
        id: 'slip', name: 'Slipstream', base_url: 'http://router:8080/v1', api_key: '', parallel: 4,
        model_parallel: { 'Qwen4-35B-A3B': 6 },
      }],
    })

    render(<RouterNodesPanel serverId="slip" serverName="Slipstream" />)

    // Active model chip on node-north shows live 1/4 + 36 tok/s
    const north = screen.getByTestId('router-node-node-north')
    expect(north.textContent).toContain('1/4')
    expect(north.textContent).toContain('36 tok/s')

    // Per-model slot dropdown shows saved override (8) and persists changes
    const qwenSlots = screen.getByTestId('router-model-slots-Qwen4-35B-A3B') as HTMLSelectElement
    expect(qwenSlots.value).toBe('8')
    fireEvent.change(qwenSlots, { target: { value: '6' } })
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith('slip', 'Qwen4-35B-A3B', 6))
  })
})

describe('TopBar Slipstream popover', () => {
  it('opens RouterNodesPanel popover when clicking a Slipstream server pill', async () => {
    useRouterStatus.setState({ byServer: { slip: ROUTER_STATUS } })
    render(<TopBar sessionId="s1" connected />)

    const pill = screen.getByTestId('server-pill-Slipstream')
    expect(pill.tagName).toBe('BUTTON')
    fireEvent.click(pill)

    const popover = screen.getByTestId('router-popover')
    expect(within(popover).getByTestId('router-node-node-north')).toBeTruthy()
    expect(within(popover).getByTestId('router-node-node-south')).toBeTruthy()
  })

  it('sums disjoint coexisting model slot budgets in the TopBar pill meter', () => {
    const bothLoaded: RouterStatus = {
      ...ROUTER_STATUS,
      models: ROUTER_STATUS.models.map((m) =>
        m.id === 'Qwen4-35B-A3B' ? { ...m, state: 'ready', nodes: ['node-south'] } : m,
      ),
    }
    useRouterStatus.setState({ byServer: { slip: bothLoaded } })
    useSettings.setState({
      settings: {
        ...useSettings.getState().settings,
        model_servers: [{
          id: 'slip', name: 'Slipstream', base_url: 'http://router:8080/v1', api_key: '', parallel: 4,
          model_parallel: { 'Qwen4-35B-A3B': 8 },
        }],
      },
    })
    useLlmQueue.setState({
      calls: [
        { id: 'g1', model: 'GLM-5.3-Flash-2.5bpw', state: 'running', since: 1, elapsed_ms: 100, server: 'slip' },
        { id: 'q1', model: 'Qwen4-35B-A3B', state: 'running', since: 1, elapsed_ms: 100, server: 'slip' },
        { id: 'q2', model: 'Qwen4-35B-A3B', state: 'running', since: 1, elapsed_ms: 100, server: 'slip' },
      ],
      speed: {},
    })

    render(<TopBar sessionId="s1" connected />)
    const pill = screen.getByTestId('server-pill-Slipstream')
    expect(within(pill).getByTestId('slot-meter').textContent).toContain('3/12')
    expect(pill.getAttribute('title')).toContain('GLM-5.3-Flash-2.5bpw (node-north) 1/4')
    expect(pill.getAttribute('title')).toContain('Qwen4-35B-A3B (node-south) 2/8')
  })
})

describe('SessionWorkerPicker & node quick-start', () => {
  it('defaults to Settings execution_model (Option 1A) and lets user pick a worker or Same as main', async () => {
    useRouterStatus.setState({ byServer: { slip: ROUTER_STATUS } })
    const setWorker = vi.spyOn(api, 'setSessionWorkerModel').mockResolvedValue({ ok: true })
    const loadSpy = vi.spyOn(api, 'routerLoad').mockResolvedValue({ ok: true, router: ROUTER_STATUS })

    render(<SessionWorkerPicker sessionId="s1" />)
    const btn = screen.getByTestId('session-worker-picker')
    expect(btn.textContent).toContain('Qwen4-35B-A3B')
    // GLM + Qwen can coexist → no warning icon
    expect(screen.queryByTestId('worker-coexist-warn')).toBeNull()

    fireEvent.click(btn)
    const menu = screen.getByTestId('worker-menu')
    expect(within(menu).getByText('Follow Settings (Qwen4-35B-A3B)')).toBeTruthy()
    expect(within(menu).getByText('Same as main')).toBeTruthy()

    // Quick-start Qwen on node-south directly from the worker picker
    const startNodes = within(menu).getByTestId('start-nodes-Qwen4-35B-A3B')
    fireEvent.click(within(startNodes).getByRole('button', { name: 'node-south' }))
    await waitFor(() => {
      expect(loadSpy).toHaveBeenCalledWith('slip', 'Qwen4-35B-A3B', ['node-south'])
      expect(setWorker).toHaveBeenCalledWith('s1', 'slip::Qwen4-35B-A3B')
    })

    // Switch to Same as main
    fireEvent.click(screen.getByTestId('session-worker-picker'))
    fireEvent.click(within(screen.getByTestId('worker-menu')).getByText('Same as main'))
    await waitFor(() => expect(setWorker).toHaveBeenCalledWith('s1', 'same'))
  })

  it('warns when main and worker cannot coexist on the Slipstream cluster', () => {
    useRouterStatus.setState({ byServer: { slip: ROUTER_STATUS } })
    useSessions.setState({
      sessions: [{
        id: 's1',
        project_id: 'p1',
        title: 'Chat',
        status: 'idle',
        pinned: 0,
        model: 'slip::Big-2Node',
        worker_model: 'slip::Qwen4-35B-A3B',
      }],
      selectedId: 's1',
    })

    render(<SessionWorkerPicker sessionId="s1" />)
    expect(screen.getByTestId('worker-coexist-warn')).toBeTruthy()
  })

  it('shows active node badges and quick-start node buttons in SessionModelPicker', async () => {
    const loadSpy = vi.spyOn(api, 'routerLoad').mockResolvedValue({ ok: true, router: ROUTER_STATUS })
    const setModel = vi.spyOn(api, 'setSessionModel').mockResolvedValue({ ok: true })

    render(<SessionModelPicker sessionId="s1" running={false} />)
    fireEvent.click(screen.getByRole('button', { name: 'Conversation model' }))

    const menu = screen.getByTestId('model-menu')
    expect(within(menu).getByTestId('node-badge-GLM-5.3-Flash-2.5bpw').textContent).toBe('node-north')
    const startNodes = within(menu).getByTestId('start-nodes-Qwen4-35B-A3B')
    fireEvent.click(within(startNodes).getByRole('button', { name: 'node-south' }))

    await waitFor(() => {
      expect(loadSpy).toHaveBeenCalledWith('slip', 'Qwen4-35B-A3B', ['node-south'])
      expect(setModel).toHaveBeenCalledWith('s1', 'slip::Qwen4-35B-A3B')
    })
  })
})
