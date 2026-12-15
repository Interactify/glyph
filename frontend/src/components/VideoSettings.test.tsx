// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'

const status = vi.fn()
vi.mock('../lib/api', () => ({ api: { videoStatus: (...a: unknown[]) => status(...a) } }))

import { VideoSettings } from './VideoSettings'

beforeEach(() => vi.clearAllMocks())

describe('VideoSettings', () => {
  it('says nothing about servers while video is off', async () => {
    status.mockResolvedValue({ enabled: false, server: null, model: null, exclusive: false, rendering: null })
    render(<VideoSettings />)
    expect(await screen.findByText(/video generation is off/i)).toBeTruthy()
  })

  it('names the model and the server, and says chat waits during a render', async () => {
    status.mockResolvedValue({ enabled: true, server: { id: 'chip', name: 'chip' }, model: 'MiniMax-H3', exclusive: true, rendering: null })
    render(<VideoSettings />)
    expect(await screen.findByText(/MiniMax-H3 on chip/)).toBeTruthy()
    expect(screen.getByText('While a video renders, chat models on the same server wait (a 5 s clip takes about a minute).')).toBeTruthy()
  })

  it('names the chat models that wait when the router says which ones do', async () => {
    status.mockResolvedValue({ enabled: true, server: { id: 'chip', name: 'chip' }, model: 'MiniMax-H3', exclusive: true, waiting_models: ['GLM-5.3-Flash'], rendering: null })
    render(<VideoSettings />)
    await screen.findByText(/MiniMax-H3 on chip/)
    expect(screen.getByText('While a video renders, GLM-5.3-Flash on the same server waits (a 5 s clip takes about a minute).')).toBeTruthy()
  })

  it('does not promise a wait when the server renders alongside chat', async () => {
    status.mockResolvedValue({ enabled: true, server: { id: 'a', name: 'a' }, model: 'm', exclusive: false, rendering: null })
    render(<VideoSettings />)
    await screen.findByText(/m on a/)
    expect(screen.queryByText(/chat models on the same server wait/)).toBeNull()
  })

  it('says plainly when no server offers a video model, with a generic hint', async () => {
    status.mockResolvedValue({ enabled: true, server: null, model: null, exclusive: false, rendering: null })
    render(<VideoSettings />)
    expect(await screen.findByText(/None of your model servers offers a video model/)).toBeTruthy()
    expect(screen.getByText(/http:\/\/<router>:8080\/v1/)).toBeTruthy()
  })

  it('tells a server that could not be asked from one that has no video model', async () => {
    status.mockResolvedValue({ enabled: true, server: null, model: null, exclusive: false, rendering: null, unreachable: ['Router'] })
    render(<VideoSettings />)
    expect(await screen.findByText(/could not reach Router/i)).toBeTruthy()
    expect(screen.queryByText(/None of your model servers offers/)).toBeNull()
  })

  it('does not say off beside a ticked box, and asks again once the save lands', async () => {
    status.mockResolvedValueOnce({ enabled: false, server: null, model: null, exclusive: false, rendering: null })
    const { rerender } = render(<VideoSettings draft={true} saved={false} />)
    expect(await screen.findByText(/Saves with Save — then Glyph looks for a video model/)).toBeTruthy()
    expect(screen.queryByText(/video generation is off/i)).toBeNull()
    status.mockResolvedValueOnce({ enabled: true, server: { id: 'c', name: 'chip' }, model: 'MiniMax-H3', exclusive: true, rendering: null })
    rerender(<VideoSettings draft={true} saved={true} />)
    await waitFor(() => expect(screen.getByText(/MiniMax-H3 on chip/)).toBeTruthy())
    expect(status).toHaveBeenCalledTimes(2)
  })
})
