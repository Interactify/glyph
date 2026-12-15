// @vitest-environment jsdom
/**
 * The pane fits its box (16/10): an expanded running row grew the strip to 471 px, the panels above
 * the composer summed past <main>, and the overflow pushed the status bar into the composer and made
 * the document itself scroll. jsdom does no layout, so these pin the classes that make the boxes
 * bounded and shrinkable; the geometry is checked headless.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { ConversationPane } from './ConversationPane'
import { RunningNow } from './RunningNow'
import { api } from '../lib/api'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
import { useSessions } from '../store/sessions'
import { useParts } from '../store/parts'

const noop = () => {}
beforeEach(() => {
  vi.restoreAllMocks()
  Element.prototype.scrollIntoView = () => {}
  vi.spyOn(api, 'getParts').mockResolvedValue({ parts: [] })
  useParts.setState({ parts: [], selectedId: null, loading: false })
  useSessions.setState({ sessions: [{ id: 's1', project_id: 'p1', title: 'T', status: 'idle', pinned: 0 }], selectedId: 's1' } as any)
  useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true } } })
})

describe('an empty composer is one row', () => {
  it('a field that grew with a long message goes back to one row when it is emptied', async () => {
    // jsdom has no layout: say the content measures 200 px, as a long draft did.
    const sh = vi.spyOn(HTMLTextAreaElement.prototype, 'scrollHeight', 'get').mockReturnValue(200)
    render(<ConversationPane sessionId="s1" projectId="p1" title="T" disabled={false} onSend={noop} onStop={noop}
             onExport={noop} onEdit={noop} onRegenerate={noop} onBranch={noop} category="" onSetCategory={noop} />)
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
    const field = screen.getByRole('textbox', { name: /message to glyph/i }) as HTMLTextAreaElement
    fireEvent.change(field, { target: { value: 'a long message\n'.repeat(12) } })
    expect(field.style.height).toBe('200px')
    fireEvent.change(field, { target: { value: '' } })
    expect(field.style.height).toBe('')        // its rows={1}, whatever an empty field measured
    sh.mockRestore()
  })
})

describe('the running-now strip is bounded', () => {
  it('caps its own height, shrinks before the composer does, and scrolls its drawer inside itself', () => {
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running: true,
      messages: [{ id: 'r', role: 'subagent', content: 'verify · Verification', refId: 'v1', status: 'running', at: 1 }] } } } as any)
    const { container } = render(
      <RunningNow sessionId="s1" openId="v1" onToggle={noop} onMain={noop}><div style={{ height: 2000 }}>thread</div></RunningNow>)
    const strip = container.querySelector('[data-running-now]') as HTMLElement
    expect(strip.className).toMatch(/\bmax-h-\[40vh\]/)
    expect(strip.className).toMatch(/\bmin-h-0\b/)
    expect(strip.className).toMatch(/\bflex-col\b/)
    const drawer = container.querySelector('[data-thread-drawer]') as HTMLElement
    expect(drawer.className).toMatch(/\bmin-h-0\b/)
    expect(drawer.className).toMatch(/\boverflow-y-auto\b/)
    expect(drawer.className).toMatch(/\bflex-1\b/)
  })
})

describe('the conversation keeps a usable height and never spills', () => {
  it('the transcript has a floor, and <main> clips rather than overflowing into the status bar', async () => {
    const { container } = render(<ConversationPane sessionId="s1" projectId="p1" title="T" disabled={false} onSend={noop}
      onStop={noop} onExport={noop} onEdit={noop} onRegenerate={noop} onBranch={noop} category="" onSetCategory={noop} />)
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
    const scroller = container.querySelector('[data-conversation-scroll]') as HTMLElement
    expect(scroller.className).toMatch(/\bmin-h-\[120px\]/)
    expect((container.querySelector('main') as HTMLElement).className).toMatch(/\boverflow-hidden\b/)
  })
})
