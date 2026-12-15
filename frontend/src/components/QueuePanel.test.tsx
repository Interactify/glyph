// @vitest-environment jsdom
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueuePanel } from './QueuePanel'
import { useQueue } from '../store/queue'
import { useLlmQueue } from '../store/llmQueue'
import { useSettings } from '../store/settings'

beforeEach(() => {
  useQueue.setState({ items: [], paused: false })
  useLlmQueue.setState({ calls: [] })
  // The panel calls load() on mount — neutralize it so it doesn't overwrite the state we seed below.
  useLlmQueue.setState({ load: async () => {} })
})

describe('QueuePanel — Model calls', () => {
  it('shows a running and a queued model call with their state', () => {
    useLlmQueue.setState({
      calls: [
        { id: 'r1', model: 'qwen-running', state: 'running', since: Date.now() / 1000 - 2, elapsed_ms: 2000 },
        { id: 'q1', model: 'qwen-queued', state: 'queued', since: Date.now() / 1000, elapsed_ms: 0 },
      ],
    })
    render(<QueuePanel onOpenSession={() => {}} />)
    expect(screen.getByText('Model calls')).toBeTruthy()
    expect(screen.getByText('qwen-running')).toBeTruthy()
    expect(screen.getByText('qwen-queued')).toBeTruthy()
    // The state Pills render as buttons — scope to them so we don't match the "Running" queue-status text.
    expect(screen.getByRole('button', { name: 'Running' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Queued' })).toBeTruthy()
  })

  it('says a call is waiting for a video, and on which server', () => {
    useSettings.setState({ settings: { ...useSettings.getState().settings, model_servers: [
      { id: 'chip', name: 'chip', base_url: 'http://x/v1', api_key: '', parallel: 1 }] } as any })
    useLlmQueue.setState({
      calls: [{ id: 'w1', model: 'qwen', state: 'waiting_media', kind: 'video', since: Date.now() / 1000 - 65, elapsed_ms: 65000, server: 'chip' }],
    })
    render(<QueuePanel onOpenSession={() => {}} />)
    expect(screen.getByText(/waiting — a video is rendering on chip$/)).toBeTruthy()
  })

  it('shows an empty line when nothing is in flight', () => {
    render(<QueuePanel onOpenSession={() => {}} />)
    expect(screen.getByText('No model calls in flight.')).toBeTruthy()
  })
})
