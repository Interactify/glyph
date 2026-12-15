// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { StaleServerNotice } from './StaleServerNotice'
import { answerOf } from './ChangesPanel'
import { api } from '../lib/api'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('a server older than what is installed says so', () => {
  it('asks for a restart, naming both commits', async () => {
    vi.spyOn(api, 'version').mockResolvedValue({ commit: '9a260546', dirty: false, loaded: '179265d4', stale: true })
    render(<StaleServerNotice connected />)
    const note = await screen.findByTestId('stale-server')
    expect(note.textContent).toMatch(/Restart Glyph/)
    expect(note.textContent).toContain('179265d4')
    expect(note.textContent).toContain('9a260546')
  })

  it('says nothing when the running code is the installed code', async () => {
    const v = vi.spyOn(api, 'version').mockResolvedValue({ commit: 'a', dirty: false, loaded: 'a', stale: false })
    render(<StaleServerNotice connected />)
    await vi.waitFor(() => expect(v).toHaveBeenCalled())
    expect(screen.queryByTestId('stale-server')).toBeNull()
  })
})

const IDLE = { state: 'idle' as const, started_at: null, finished_at: null, error: null, tail: [] }

describe('an interface older than the code says so and rebuilds itself', () => {
  it('offers Rebuild, follows the build, and asks for a reload when it is done', async () => {
    vi.spyOn(api, 'version').mockResolvedValue({ commit: 'a', dirty: false, loaded: 'a', stale: false, ui_built: 'b', ui_stale: true })
    const start = vi.spyOn(api, 'rebuildUi').mockResolvedValue({ ...IDLE, ok: true, state: 'running', tail: ['vite v5 building'] })
    const poll = vi.spyOn(api, 'uiBuild').mockResolvedValue({ ...IDLE, state: 'done', tail: ['✓ built in 1.3s'] })
    render(<StaleServerNotice connected servesBuild />)
    const note = await screen.findByTestId('stale-ui')
    expect(note.textContent).toMatch(/The interface is older than the code/)
    expect(screen.queryByTestId('stale-server')).toBeNull()      // the backend itself is current
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Rebuild' })) })
    expect(start).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('stale-ui').textContent).toMatch(/Rebuilding the interface…\s*vite v5 building/)
    await vi.waitFor(() => expect(poll).toHaveBeenCalled(), { timeout: 3000 })
    await screen.findByRole('button', { name: 'Reload' })
    expect(screen.getByTestId('stale-ui').textContent).toMatch(/reload to use it/)
  })

  it('says why a rebuild was refused instead of pretending it started', async () => {
    vi.spyOn(api, 'version').mockResolvedValue({ commit: 'a', dirty: false, ui_stale: true })
    vi.spyOn(api, 'rebuildUi').mockResolvedValue({ ...IDLE, ok: false, error: 'the interface can only be rebuilt locally' })
    render(<StaleServerNotice connected servesBuild />)
    fireEvent.click(await screen.findByRole('button', { name: 'Rebuild' }))
    await screen.findByRole('button', { name: 'Try again' })
    expect(screen.getByTestId('stale-ui').textContent).toContain('can only be rebuilt locally')
  })

  it('says nothing when the interface was built from the current code', async () => {
    const v = vi.spyOn(api, 'version').mockResolvedValue({ commit: 'a', dirty: false, ui_built: 'a', ui_stale: false })
    render(<StaleServerNotice connected servesBuild />)
    await vi.waitFor(() => expect(v).toHaveBeenCalled())
    expect(screen.queryByTestId('stale-ui')).toBeNull()
  })
})

describe('an action the server did not answer in its own words', () => {
  it('says a restart is owed when the route is unknown, rather than a generic failure', () => {
    expect(answerOf({ detail: 'Method Not Allowed' } as never, 'Nothing was discarded'))
      .toBe('Nothing was discarded: the running Glyph does not know this action yet — restart Glyph')
    expect(answerOf({ error: 'that file has no uncommitted change' }, 'x')).toBe('that file has no uncommitted change')
    expect(answerOf({}, 'Nothing was discarded')).toBe('Nothing was discarded')
  })
})

describe('in development (Vite serves the sources) the build is not what you see', () => {
  it('never asks to rebuild an interface the page is not using, but still flags a stale backend', async () => {
    // 2026-10-09: the person runs `npm run dev`; the banner kept asking them to rebuild frontend/dist,
    // which their window never loads — every merge made dist "old" again.
    const v = vi.spyOn(api, 'version').mockResolvedValue({ commit: 'a', dirty: false, loaded: 'b', stale: true, ui_built: 'c', ui_stale: true })
    render(<StaleServerNotice connected servesBuild={false} />)
    await screen.findByTestId('stale-server')
    expect(v).toHaveBeenCalled()
    expect(screen.queryByTestId('stale-ui')).toBeNull()
  })
})
