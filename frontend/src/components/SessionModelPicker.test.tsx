// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, type MockInstance } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { SessionModelPicker } from './SessionModelPicker'
import { api, type ChatModels } from '../lib/api'
import { useSessions } from '../store/sessions'
import { useChatModels, runModelCommand, modelPaletteActions, resetChatModelsLoad } from '../lib/sessionModel'
import { useConfirm } from '../store/confirm'
import { useToasts } from '../store/toasts'

const LISTING: ChatModels = {
  follow: { ref: 'chip::glm-5.3-flash' },
  servers: [
    { id: 'chip', name: 'chip', reachable: true, models: [
      { id: 'glm-5.3-flash', ref: 'chip::glm-5.3-flash', status: 'ready', context: 850000, concurrent_with_video: true },
      { id: 'qwen3.8-flash-next', ref: 'chip::qwen3.8-flash-next', status: 'stopped', context: 262144, concurrent_with_video: false },
      { id: 'qwen3.6-27b', ref: 'chip::qwen3.6-27b', status: 'loading', context: null, concurrent_with_video: null },
    ] },
    { id: 'far', name: 'far', reachable: false, models: [] },
  ],
}

const session = (over = {}) => ({ id: 's1', project_id: 'p', title: 'T', status: 'idle', pinned: 0, model: '', ...over })

let patch: MockInstance<typeof api.setSessionModel>
beforeEach(() => {
  resetChatModelsLoad()
  useSessions.setState({ sessions: [session()] as never, selectedId: 's1' })
  useChatModels.setState({ listing: LISTING, fromNext: {} })
  useToasts.setState({ toasts: [] })
  vi.spyOn(api, 'chatModels').mockResolvedValue(LISTING)
  patch = vi.spyOn(api, 'setSessionModel').mockResolvedValue({ ok: true })
})

const open = async (running = false) => {
  render(<SessionModelPicker sessionId="s1" running={running} />)
  await act(async () => {})
  fireEvent.click(screen.getByLabelText('Conversation model'))
}

describe('SessionModelPicker', () => {
  it('shows Follow Settings with the followed model, or the chosen id', async () => {
    const { unmount } = render(<SessionModelPicker sessionId="s1" running={false} />)
    expect(screen.getByLabelText('Conversation model').textContent).toContain('Follow Settings (glm-5.3-flash)')
    unmount()
    useSessions.setState({ sessions: [session({ model: 'chip::qwen3.6-27b' })] as never })
    render(<SessionModelPicker sessionId="s1" running={false} />)
    expect(screen.getByLabelText('Conversation model').textContent).toContain('qwen3.6-27b')
  })

  it('groups by server with context, status dot, video note and an unreachable server greyed', async () => {
    await open()
    const menu = screen.getByTestId('model-menu')
    expect(menu.textContent).toContain('850k')
    expect(menu.textContent).toContain('262k')
    expect(menu.textContent).toContain('runs beside video')
    expect(menu.textContent).toContain('waits for video')
    expect(screen.getByTestId('status-ready')).toBeTruthy()
    expect(screen.getByTestId('status-loading')).toBeTruthy()
    expect(screen.getByTestId('status-stopped')).toBeTruthy()
    expect(menu.textContent).toContain('far · could not reach')
  })

  it('a ready model applies at once', async () => {
    await open()
    fireEvent.click(screen.getByRole('option', { name: /^glm-5\.3-flash/ }))
    await waitFor(() => expect(patch).toHaveBeenCalledWith('s1', 'chip::glm-5.3-flash'))
    expect(useSessions.getState().sessions[0].model).toBe('chip::glm-5.3-flash')
  })

  it('a stopped model asks with the exact line and applies only on confirm', async () => {
    await open()
    fireEvent.click(screen.getByRole('option', { name: /qwen3.8-flash-next/ }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    expect(useConfirm.getState().opts?.body).toBe(
      'qwen3.8-flash-next is stopped on chip — starting it takes ~20 s, and may stop another model other conversations are using.')
    expect(patch).not.toHaveBeenCalled()
    act(() => useConfirm.getState().respond(false))
    await act(async () => {})
    expect(patch).not.toHaveBeenCalled()

    fireEvent.click(screen.getByLabelText('Conversation model'))
    fireEvent.click(screen.getByRole('option', { name: /qwen3.8-flash-next/ }))
    await waitFor(() => expect(useConfirm.getState().open).toBe(true))
    act(() => useConfirm.getState().respond(true))
    await waitFor(() => expect(patch).toHaveBeenCalledWith('s1', 'chip::qwen3.8-flash-next'))
  })

  it('Follow Settings sends an empty model', async () => {
    useSessions.setState({ sessions: [session({ model: 'chip::qwen3.6-27b' })] as never })
    await open()
    fireEvent.click(screen.getByRole('option', { name: /^Follow Settings/ }))
    await waitFor(() => expect(patch).toHaveBeenCalledWith('s1', ''))
  })

  it('a refusal is an error toast and leaves the model alone', async () => {
    patch.mockResolvedValue({ ok: false, error: 'No such model' })
    await open()
    fireEvent.click(screen.getByRole('option', { name: /^glm-5\.3-flash/ }))
    await waitFor(() => expect(useToasts.getState().toasts[0]?.type).toBe('error'))
    expect(useToasts.getState().toasts[0].text).toBe('No such model')
    expect(useSessions.getState().sessions[0].model).toBe('')
  })

  it('while running, a change reads "from the next message" until the run ends', async () => {
    useSessions.setState({ sessions: [session({ status: 'running' })] as never })
    const { rerender } = render(<SessionModelPicker sessionId="s1" running />)
    await act(async () => {})
    fireEvent.click(screen.getByLabelText('Conversation model'))
    fireEvent.click(screen.getByRole('option', { name: /^glm-5\.3-flash/ }))
    await screen.findByText('from the next message')
    rerender(<SessionModelPicker sessionId="s1" running={false} />)
    expect(screen.queryByText('from the next message')).toBeNull()
  })

  it('on a phone the menu is a bottom sheet (the md: classes make it a popover)', async () => {
    await open()
    const cls = screen.getByTestId('model-menu').className
    expect(cls).toContain('fixed inset-x-0 bottom-0')
    expect(cls).toContain('md:absolute')
    expect(screen.getByTestId('model-menu-scrim').className).toContain('fixed inset-0')
  })
})

describe('/model', () => {
  it('one match sets it', async () => {
    expect(await runModelCommand('s1', '27b')).toBe('')
    expect(patch).toHaveBeenCalledWith('s1', 'chip::qwen3.6-27b')
  })
  it('two matches lists them and sets nothing', async () => {
    const note = await runModelCommand('s1', 'qwen')
    expect(note).toContain('qwen3.8-flash-next')
    expect(note).toContain('qwen3.6-27b')
    expect(patch).not.toHaveBeenCalled()
  })
  it('default clears it', async () => {
    await runModelCommand('s1', 'default')
    expect(patch).toHaveBeenCalledWith('s1', '')
  })
})

describe('⌘K', () => {
  it('lists the models for the open session, and Follow Settings once one is chosen', () => {
    const labels = modelPaletteActions('s1', 'chip::glm-5.3-flash', LISTING).map((a) => a.label)
    expect(labels).toEqual(['Model: follow Settings', 'Model: qwen3.8-flash-next', 'Model: qwen3.6-27b'])
    expect(modelPaletteActions(null, '', LISTING)).toEqual([])
  })
})

describe('loading the listing', () => {
  it('two loads at once make one request; a load within 10 s makes none', async () => {
    useChatModels.setState({ listing: null })
    const spy = vi.mocked(api.chatModels)
    spy.mockClear()
    await Promise.all([useChatModels.getState().load(), useChatModels.getState().load()])
    expect(spy).toHaveBeenCalledTimes(1)
    await useChatModels.getState().load()
    expect(spy).toHaveBeenCalledTimes(1)
  })
})

describe('from the next message', () => {
  it('is not set when the run ended while the PATCH was in flight', async () => {
    useSessions.setState({ sessions: [session({ status: 'running' })] as never })
    patch.mockImplementation(async () => {
      useSessions.setState({ sessions: [session({ status: 'idle' })] as never })
      return { ok: true }
    })
    const { chooseModel } = await import('../lib/sessionModel')
    await chooseModel('s1', 'chip::glm-5.3-flash')
    expect(useChatModels.getState().fromNext.s1).toBeUndefined()
  })
  it('the note shows only while running', async () => {
    useChatModels.setState({ fromNext: { s1: true } })
    render(<SessionModelPicker sessionId="s1" running={false} />)
    expect(screen.queryByText('from the next message')).toBeNull()
  })
})

describe('/category', () => {
  it('is a slash command, so the category keeps a keyboard path', async () => {
    const { parseSlash } = await import('../lib/slash')
    expect(parseSlash('/category code')).toEqual({ name: 'category', rest: 'code' })
  })
})
