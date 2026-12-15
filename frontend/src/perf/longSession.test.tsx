// @vitest-environment jsdom
// A3 Task 3 as tests: a long session opens with one page of rows mounted, and the page above arrives
// as the person scrolls up to it with the row they were reading kept where it was. jsdom lays nothing
// out, so the scroller's height is given one (100px a mounted row) and what is asserted is the render
// count and that the scroll-restoration path runs with the page's height as its delta.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { api } from '../lib/api'
import { ConversationPane } from '../components/ConversationPane'
import { ActivityPanel } from '../components/ActivityPanel'
import { useSessionState, EMPTY_SLICE, type Message, type ActivityRow } from '../store/sessionState'
import { useSessions } from '../store/sessions'
import { useParts } from '../store/parts'
import { anchoredScrollTop, ROW_PAGE } from '../lib/useWindowedRows'

const FS = 'node:fs'
const { readFileSync } = (await import(/* @vite-ignore */ FS)) as { readFileSync: (p: string, enc: string) => string }
const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
const indexCss = readFileSync(HERE.replace(/perf\/longSession\.test\.tsx$/, 'index.css'), 'utf8')

// ---- IntersectionObserver, driven by hand -----------------------------------------------------
type Obs = { cb: IntersectionObserverCallback; targets: Element[]; root: Element | null; margin: string; live: boolean }
let observers: Obs[] = []
class FakeIO {
  o: Obs
  constructor(cb: IntersectionObserverCallback, init?: IntersectionObserverInit) {
    this.o = { cb, targets: [], root: (init?.root as Element) ?? null, margin: init?.rootMargin ?? '', live: true }
    observers.push(this.o)
  }
  observe(t: Element) { this.o.targets.push(t) }
  unobserve() {}
  disconnect() { this.o.live = false }
  takeRecords() { return [] }
}
/** The sentinel scrolls into view: every live observer watching it hears so. */
function reach(el: Element) {
  for (const o of observers.filter((x) => x.live && x.targets.includes(el))) {
    act(() => { o.cb([{ isIntersecting: true, target: el } as unknown as IntersectionObserverEntry], {} as IntersectionObserver) })
  }
}

// ---- a 5,000-row session ----------------------------------------------------------------------
function history(n: number): Message[] {
  // Every third row a tool call, the rest assistant prose — the mix a long plan run leaves.
  return Array.from({ length: n }, (_, i): Message => i % 3 === 0
    ? { id: `m${i}`, role: 'tool', tool: 'shell', args: JSON.stringify({ command: `echo row-${i}` }),
        content: '', status: 'done', result: { output: `row-${i}` }, summary: `row-${i}` }
    : { id: `m${i}`, role: 'assistant', content: `reply row-${i}.` })
}
function seed(sid: string, messages: Message[], extra: Partial<typeof EMPTY_SLICE> = {}) {
  useSessionState.setState((s) => ({ slices: { ...s.slices, [sid]: { ...EMPTY_SLICE, loaded: true, messages, ...extra } } }))
}
const noop = () => {}
function pane(sid: string) {
  return (
    <ConversationPane sessionId={sid} projectId="p1" title="Long" disabled={false} onSend={noop} onStop={noop}
      onExport={noop} onEdit={noop} onRegenerate={noop} onBranch={noop} category="" onSetCategory={noop} />
  )
}
const scroller = () => document.querySelector('[data-conversation-scroll]') as HTMLElement
const rows = () => Array.from(scroller().querySelectorAll('[data-row]')) as HTMLElement[]
const rowIds = () => rows().map((r) => r.textContent ?? '')
const sentinel = () => document.querySelector('[data-older-sentinel]') as HTMLElement | null

/** jsdom has no layout: give the scroller one. 100px a mounted row; scrollTop records every write. */
function layout(el: HTMLElement, clientHeight = 800) {
  const writes: number[] = []
  let top = 0
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => el.querySelectorAll('[data-row]').length * 100 })
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => clientHeight })
  Object.defineProperty(el, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = v; writes.push(v) } })
  return { writes, set: (v: number) => { top = v } }
}

let scrolledIntoView: ReturnType<typeof vi.fn>
beforeEach(() => {
  observers = []
  vi.stubGlobal('IntersectionObserver', FakeIO)
  scrolledIntoView = vi.fn()
  ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = scrolledIntoView
  // The pane's and the composer's own mount-time reads are not the subject here. Left unanswered, they
  // update nothing — answered, each landed after the test's synchronous act() and React said so, 25
  // times a run (A3 final review M2).
  vi.spyOn(api, 'getParts').mockReturnValue(new Promise(() => {}))
  useParts.setState({ parts: [], selectedId: null, loading: false })
  useSessions.setState({ sessions: [], selectedId: null })
  useSessionState.setState({ slices: {} })
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('a long session opens with one page of rows', () => {
  it('renders the last 150 of 5,000 rows, not 5,000', () => {
    seed('s1', history(5000))
    render(pane('s1'))
    expect(ROW_PAGE).toBe(150)
    expect(rows().length).toBe(150)
    expect(rows().length).toBeLessThanOrEqual(150)
    // The LAST page: the newest row is there, the one just before the window is not.
    expect(rowIds()[149]).toContain('row-4999')
    expect(rowIds()[0]).toContain('row-4850')
    expect(scroller().textContent).not.toContain('row-4849.')
    // And it opened at the bottom, as before.
    expect(scrolledIntoView).toHaveBeenCalled()
    expect(sentinel()?.textContent).toMatch(/4,850 earlier messages/)
  })

  it('a running session reopened mid-run windows over its history and its live rows together', () => {
    // The socket's rows land first, then the timeline: the window is the last page of BOTH.
    const h = useSessionState.getState().handleEvent
    for (let i = 0; i < 10; i++) h({ type: 'assistant_message_complete', content: `live-${i}.`, session_id: 's1' } as never)
    useSessionState.getState().rehydrate('s1', Array.from({ length: 200 }, (_, i) => (
      { kind: 'message' as const, id: `db${i}`, seq: i, role: 'assistant', content: `hist-${i}.`, at: '2026-09-25 09:00:00' })))
    render(pane('s1'))
    expect(rows().length).toBe(150)
    expect(rowIds()[0]).toContain('hist-60.')
    expect(rowIds()[139]).toContain('hist-199.')
    expect(rowIds()[140]).toContain('live-0.')
    expect(rowIds()[149]).toContain('live-9.')
    expect(sentinel()?.textContent).toMatch(/60 earlier messages/)
    // The page control still reaches the history above.
    reach(sentinel()!)
    expect(rows().length).toBe(210)
    expect(rowIds()[0]).toContain('hist-0.')
  })

  it('a session shorter than a page mounts everything and has no sentinel', () => {
    seed('s1', history(40))
    render(pane('s1'))
    expect(rows().length).toBe(40)
    expect(sentinel()).toBeNull()
  })

  it('every row skips layout off-screen, sized by its kind', () => {
    seed('s1', history(300))
    render(pane('s1'))
    const tool = rows().find((r) => r.querySelector('[data-status-glyph]'))!
    expect(tool.className).toContain('g-cv-line')
    const prose = rows().find((r) => r.textContent?.includes('reply row-'))!
    expect(prose.className).toContain('g-cv-block')
    const css = indexCss.replace(/\/\*[\s\S]*?\*\//g, '')
    expect(css).toMatch(/\.g-cv-line\s*\{[^}]*content-visibility:\s*auto;[^}]*contain-intrinsic-size:\s*auto 28px;/)
    expect(css).toMatch(/\.g-cv-block\s*\{[^}]*content-visibility:\s*auto;[^}]*contain-intrinsic-size:\s*auto 120px;/)
  })
})

describe('scrolling up to the top sentinel', () => {
  it('adds the previous page and keeps the anchor row in place (scrollHeight delta)', () => {
    seed('s1', history(5000))
    render(pane('s1'))
    const el = scroller()
    const { writes, set } = layout(el)
    set(40)  // the person is near the top of the loaded page, reading row 4850
    const anchor = rows()[0]
    const io = observers.find((o) => o.live && o.targets.includes(sentinel()!))!
    // The observer looks ahead of the person inside the conversation's own scroller.
    expect(io.root).toBe(el)
    expect(io.margin).toBe('600px 0px 0px 0px')

    reach(sentinel()!)

    expect(rows().length).toBe(300)
    expect(rowIds()[0]).toContain('row-4700')
    // The row that was first is the same element, now at index 150 — mounted once, not remounted.
    expect(rows()[150]).toBe(anchor)
    // The restore ran with the page's height as its delta: 40 + (300 - 150) * 100.
    expect(writes.at(-1)).toBe(40 + 150 * 100)
    expect(writes.at(-1)).toBe(anchoredScrollTop({ height: 15000, top: 40 }, 30000))
  })

  it('pages all the way back, and the sentinel goes when nothing is left above', () => {
    seed('s1', history(400))
    render(pane('s1'))
    layout(scroller())
    reach(sentinel()!)          // 250 → 100
    expect(rows().length).toBe(300)
    reach(sentinel()!)          // 100 → 0
    expect(rows().length).toBe(400)
    expect(rowIds()[0]).toContain('row-0')
    expect(sentinel()).toBeNull()
  })

  it('the sentinel is also a button, for a keyboard and for no IntersectionObserver', () => {
    vi.stubGlobal('IntersectionObserver', undefined)
    seed('s1', history(5000))
    render(pane('s1'))
    const { writes } = layout(scroller())
    fireEvent.click(screen.getByRole('button', { name: /4,850 earlier messages/ }))
    expect(rows().length).toBe(300)
    expect(writes.at(-1)).toBe(150 * 100)
  })

  // A3 final review M5: find-in-page only sees mounted rows. "show all" mounts every earlier row on
  // purpose, for the person who wants ⌘F across the whole session — the row they were reading stays put.
  it('"show all" mounts every earlier row, keeping the reader in place', () => {
    seed('s1', history(5000))
    render(pane('s1'))
    const { writes, set } = layout(scroller())
    set(40)
    const anchor = rows()[0]
    fireEvent.click(screen.getByRole('button', { name: /show all/i }))
    expect(rows().length).toBe(5000)
    expect(rowIds()[0]).toContain('row-0')
    expect(rows()[4850]).toBe(anchor)
    expect(writes.at(-1)).toBe(40 + 4850 * 100)
    expect(sentinel()).toBeNull()
  })

  it('new rows arriving below grow the window instead of sliding it', () => {
    seed('s1', history(5000))
    render(pane('s1'))
    layout(scroller())
    reach(sentinel()!)
    const first = rows()[0]
    act(() => { seed('s1', [...history(5000), { id: 'new', role: 'assistant', content: 'reply new.' }]) })
    expect(rows().length).toBe(301)
    expect(rows()[0]).toBe(first)
  })

  it('a truncated history (edit & re-run) falls back to its last page', () => {
    seed('s1', history(5000))
    render(pane('s1'))
    layout(scroller())
    reach(sentinel()!)  // window starts at 4700
    act(() => { seed('s1', history(4000)) })
    expect(rows().length).toBe(150)
    expect(rowIds()[0]).toContain('row-3850')
  })

  it('opening another session starts again at its last page', () => {
    seed('s1', history(5000))
    seed('s2', history(1000))
    const { rerender } = render(pane('s1'))
    layout(scroller())
    reach(sentinel()!)
    expect(rows().length).toBe(300)
    rerender(pane('s2'))
    expect(rows().length).toBe(150)
    expect(rowIds()[0]).toContain('row-850')
  })
})

describe('what a long session keeps doing', () => {
  it('follows a streaming reply only while the person is at the bottom', () => {
    seed('s1', history(5000), { running: true })
    render(pane('s1'))
    const { set } = layout(scroller())
    // At the bottom: 150 rows × 100 = 15,000 tall, 800 shown.
    set(15000 - 800)
    scrolledIntoView.mockClear()
    act(() => { useSessionState.setState((s) => ({ slices: { ...s.slices, s1: { ...s.slices.s1, draft: 'tok' } } })) })
    expect(scrolledIntoView).toHaveBeenCalled()
    // Scrolled up to read: a token does not pull them down.
    set(2000)
    scrolledIntoView.mockClear()
    act(() => { useSessionState.setState((s) => ({ slices: { ...s.slices, s1: { ...s.slices.s1, draft: 'tok tok' } } })) })
    expect(scrolledIntoView).not.toHaveBeenCalled()
  })

  it('a session whose history lands after it opened still opens at its last page', () => {
    // The pane mounts before the read of history answers: the window is chosen when the rows arrive,
    // not frozen at "everything" by the empty first render.
    seed('s1', [])
    render(pane('s1'))
    scrolledIntoView.mockClear()
    act(() => { seed('s1', history(5000)) })
    expect(rows().length).toBe(150)
    expect(scrolledIntoView).toHaveBeenCalled()
    reach(sentinel()!)
    expect(rows().length).toBe(300)
  })

  it('a row in a paged-in window still opens its view (every action opens)', () => {
    seed('s1', history(5000))
    render(pane('s1'))
    layout(scroller())
    reach(sentinel()!)
    const toolRow = rows()[1]  // row-4701: a tool row, from the page just loaded
    expect(toolRow.textContent).toContain('row-4701')
    const btn = toolRow.querySelector('button[aria-expanded]') as HTMLButtonElement
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(btn)
    expect(btn.getAttribute('aria-expanded')).toBe('true')
    expect(toolRow.querySelector('[data-action-detail]')).not.toBeNull()
  })
})

describe('the activity list pages too', () => {
  it('mounts the newest 150 of 5,000 steps and the next page at the sentinel', () => {
    const activity: ActivityRow[] = Array.from({ length: 5000 }, (_, i) => ({
      id: `a${i}`, tool: 'shell', args: JSON.stringify({ command: `echo step-${i}` }), status: 'done', summary: `step-${i}`,
    } as ActivityRow))
    seed('s1', [], { activity })
    const { container } = render(<ActivityPanel sessionId="s1" />)
    const steps = () => container.querySelectorAll('.g-cv-line')
    expect(steps().length).toBe(150)
    expect(steps()[0].textContent).toContain('step-4999')  // newest first
    reach(container.querySelector('[data-older-sentinel]')!)
    expect(steps().length).toBe(300)
    expect(steps()[0].textContent).toContain('step-4999')
  })
})

// ---- V3: the open lands at the newest message after the rows have their real heights -----------
// Measured on a real browser with 400 messages, the open landed ~1,770 px above the bottom: the jump
// ran while every row still had its `contain-intrinsic-size` estimate, and the rows then laid out
// taller. The list is held at the bottom while its size settles — until the person scrolls up.
type RO = { cb: ResizeObserverCallback; targets: Element[]; live: boolean }
let resizeObservers: RO[] = []
class FakeRO {
  o: RO
  constructor(cb: ResizeObserverCallback) {
    this.o = { cb, targets: [], live: true }
    resizeObservers.push(this.o)
  }
  observe(t: Element) { this.o.targets.push(t) }
  unobserve() {}
  disconnect() { this.o.live = false }
}
/** The list laid out again at a new size: every live observer watching something in it hears so. */
function resized() {
  for (const o of resizeObservers.filter((x) => x.live && x.targets.length)) {
    act(() => { o.cb(o.targets.map((target) => ({ target }) as ResizeObserverEntry), {} as ResizeObserver) })
  }
}
/** A scroller whose content height the test sets, as the rows lay out. */
function growable(el: HTMLElement, clientHeight = 800) {
  let height = 0
  let top = 0
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => height })
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => clientHeight })
  Object.defineProperty(el, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = Math.max(0, Math.min(v, height - clientHeight)) } })
  return {
    grow: (h: number) => { height = h },
    get top() { return top },
    scrollTo: (v: number) => { top = v },
  }
}

describe('opening a long session lands at the newest message (V3)', () => {
  beforeEach(() => {
    resizeObservers = []
    vi.stubGlobal('ResizeObserver', FakeRO)
  })

  it('rows growing to their real heights after the open keep the list at the bottom', () => {
    seed('s1', history(400))
    render(pane('s1'))
    const box = growable(scroller())
    // The estimates: 150 rows laid out at ~120 px…
    box.grow(18_000)
    resized()
    expect(box.top).toBe(18_000 - 800)
    // …then at their real ~380 px, a little at a time.
    box.grow(40_000)
    resized()
    box.grow(57_000)
    resized()
    expect(box.top).toBe(57_000 - 800)
  })

  it.each([
    ['the wheel', (el: HTMLElement) => fireEvent.wheel(el, { deltaY: -120 })],
    ['the scrollbar', (el: HTMLElement) => fireEvent.pointerDown(el)],
    ['a touch drag', (el: HTMLElement) => fireEvent.touchMove(el)],
    ['the keyboard', (el: HTMLElement) => fireEvent.keyDown(el, { key: 'PageUp' })],
    // Tabbing onto a row and opening it grows the list: that row must not be scrolled away.
    ['focus moving onto a row', (el: HTMLElement) => fireEvent.focusIn(el.querySelector('[data-row] button') ?? el)],
  ])('a person who scrolls up with %s is never pulled back down', (_how, scrollUp) => {
    seed('s1', history(400))
    render(pane('s1'))
    const box = growable(scroller())
    box.grow(18_000)
    resized()
    expect(box.top).toBe(17_200)
    scrollUp(scroller())
    box.scrollTo(9_000)
    box.grow(40_000)
    resized()
    expect(box.top).toBe(9_000)
  })

  it('a wheel DOWN at the bottom does not let go', () => {
    seed('s1', history(400))
    render(pane('s1'))
    const box = growable(scroller())
    box.grow(18_000)
    resized()
    fireEvent.wheel(scroller(), { deltaY: 120 })
    box.grow(20_000)
    resized()
    expect(box.top).toBe(19_200)
  })

  it('opening another session holds that one at the bottom again', () => {
    seed('s1', history(400))
    seed('s2', history(300))
    const { rerender } = render(pane('s1'))
    const box = growable(scroller())
    box.grow(18_000)
    resized()
    fireEvent.wheel(scroller(), { deltaY: -120 })
    box.scrollTo(1_000)
    rerender(pane('s2'))
    box.grow(30_000)
    resized()
    expect(box.top).toBe(29_200)
  })

  it('what is observed is the list itself, inside the scroller — and the scroller\'s own box', () => {
    seed('s1', history(400))
    render(pane('s1'))
    const watched = resizeObservers.filter((o) => o.live).flatMap((o) => o.targets)
    // The list, for the pin while it settles; the scroller itself, so the running-now strip taking
    // height below it keeps a reader at the bottom there (lib/useStayAtBottom). Never a row.
    expect(watched).toHaveLength(2)
    const inside = watched.filter((t) => t !== scroller())
    expect(inside).toHaveLength(1)
    expect(inside[0].parentElement).toBe(scroller())
    expect(inside[0].querySelectorAll('[data-row]').length).toBe(150)
  })
})

// ---- V4: the pixel field never shows through the conversation's text ---------------------------
describe('the conversation text sits on an opaque surface (V4)', () => {
  it('every row and the live reply are on the page colour; the gutters around them are not', () => {
    seed('s1', history(40), { running: true, draft: 'streaming reply', reasoningDraft: 'thinking about it' })
    render(pane('s1'))
    const surface = scroller().querySelector('[data-conversation-list]') as HTMLElement
    expect(surface).not.toBeNull()
    expect(surface.parentElement).toBe(scroller())
    expect(surface.className).toContain('bg-[var(--bg)]')
    for (const r of rows()) expect(surface.contains(r)).toBe(true)
    expect(surface.textContent).toContain('streaming reply')
    expect(surface.textContent).toContain('thinking about it')
    // The scroller keeps its padding and stays see-through: the field shows in the gutters.
    expect(scroller().className).toContain('p-4')
    expect(scroller().className).not.toMatch(/\bbg-/)
    expect(surface.className).not.toMatch(/\bp-4\b/)
  })
})
