import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, act } from '@testing-library/react'
import { PixelField, MAX_SQUARES, FIELD_FPS, fieldCount, layoutField, makeThrottle, twinkleAlpha } from './PixelField'

// A fake 2D context: records what was drawn. jsdom has no canvas.
function fakeCtx() {
  return {
    fillStyle: '', globalAlpha: 1,
    setTransform: vi.fn(), clearRect: vi.fn(), fillRect: vi.fn(),
  }
}

let ctx: ReturnType<typeof fakeCtx>
let frames: Map<number, FrameRequestCallback>
let nextId: number
let raf: ReturnType<typeof vi.fn>
let caf: ReturnType<typeof vi.fn>
let visibility: DocumentVisibilityState

/** Run the pending animation frame(s) at time `t`. */
function runFrame(t: number) {
  const pending = [...frames.entries()]
  frames.clear()
  for (const [, cb] of pending) cb(t)
}

function setVisibility(v: DocumentVisibilityState) {
  visibility = v
  document.dispatchEvent(new Event('visibilitychange'))
}

beforeEach(() => {
  ctx = fakeCtx()
  frames = new Map()
  nextId = 1
  raf = vi.fn((cb: FrameRequestCallback) => { const id = nextId++; frames.set(id, cb); return id })
  caf = vi.fn((id: number) => { frames.delete(id) })
  vi.stubGlobal('requestAnimationFrame', raf)
  vi.stubGlobal('cancelAnimationFrame', caf)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => ctx as unknown as CanvasRenderingContext2D)
  visibility = 'visible'
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility)
  document.documentElement.dataset.motion = 'full'
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  delete document.documentElement.dataset.motion
})

describe('PixelField', () => {
  it('is one aria-hidden canvas that takes no pointer events', () => {
    const { container } = render(<PixelField />)
    const canvases = container.querySelectorAll('canvas')
    expect(canvases).toHaveLength(1)
    expect(canvases[0].getAttribute('aria-hidden')).toBe('true')
    expect(canvases[0].style.pointerEvents).toBe('none')
  })

  it('does not start its loop when motion is off', () => {
    document.documentElement.dataset.motion = 'off'
    render(<PixelField />)
    expect(raf).not.toHaveBeenCalled()
    expect(ctx.fillRect).not.toHaveBeenCalled()
  })

  it('does not start its loop under reduced motion either', () => {
    document.documentElement.dataset.motion = 'reduced'
    render(<PixelField />)
    expect(raf).not.toHaveBeenCalled()
  })

  it('starts under full motion and draws squares', () => {
    render(<PixelField />)
    expect(raf).toHaveBeenCalledTimes(1)
    runFrame(0)
    runFrame(100)
    expect(ctx.fillRect).toHaveBeenCalled()
  })

  it('stops on hidden and starts again on visible', () => {
    render(<PixelField />)
    runFrame(0)
    expect(frames.size).toBe(1)
    act(() => setVisibility('hidden'))
    expect(caf).toHaveBeenCalled()
    expect(frames.size).toBe(0)
    const before = raf.mock.calls.length
    act(() => setVisibility('visible'))
    expect(raf.mock.calls.length).toBe(before + 1)
    expect(frames.size).toBe(1)
  })

  it('does not start while the tab is hidden', () => {
    visibility = 'hidden'
    render(<PixelField />)
    expect(raf).not.toHaveBeenCalled()
  })

  it('stops when motion is switched off, and clears what it drew', async () => {
    render(<PixelField />)
    runFrame(0)
    await act(async () => { document.documentElement.dataset.motion = 'off' })
    expect(frames.size).toBe(0)
    // the whole canvas, not one square: reduced/off means no field, not a frozen one
    expect(ctx.clearRect).toHaveBeenLastCalledWith(0, 0, window.innerWidth, window.innerHeight)
  })

  it('cancels its frame and listeners on unmount', () => {
    const { unmount } = render(<PixelField />)
    unmount()
    expect(frames.size).toBe(0)
    act(() => setVisibility('hidden'))
    act(() => setVisibility('visible'))
    expect(frames.size).toBe(0)
  })

  it('never draws more than MAX_SQUARES in one frame', () => {
    vi.stubGlobal('innerWidth', 3840)
    vi.stubGlobal('innerHeight', 2160)
    render(<PixelField />)
    runFrame(0)
    expect(ctx.fillRect.mock.calls.length).toBeLessThanOrEqual(MAX_SQUARES)
  })

  it('re-reads the theme colours on a theme change, not per frame', async () => {
    const spy = vi.spyOn(window, 'getComputedStyle')
    render(<PixelField />)
    const afterMount = spy.mock.calls.length
    for (let t = 0; t < 2000; t += 16.7) runFrame(t)
    expect(spy.mock.calls.length).toBe(afterMount)
    await act(async () => { document.documentElement.dataset.theme = 'nord' })
    expect(spy.mock.calls.length).toBeGreaterThan(afterMount)
  })
})

describe('the field is cheap', () => {
  it('holds at most 200 squares on any screen, fewer on a small one', () => {
    expect(MAX_SQUARES).toBeLessThanOrEqual(200)
    expect(fieldCount(7680, 4320)).toBe(MAX_SQUARES)
    expect(fieldCount(1440, 900)).toBeGreaterThan(40)
    expect(fieldCount(1440, 900)).toBeLessThan(MAX_SQUARES)
    expect(fieldCount(375, 812)).toBeLessThan(fieldCount(1440, 900))
    expect(fieldCount(0, 0)).toBe(0)
  })

  it('lays squares out on a grid with no two overlapping, sized 3 or 5 px', () => {
    const sq = layoutField(1440, 900)
    expect(sq.length).toBe(fieldCount(1440, 900))
    const cells = new Set(sq.map((s) => `${s.x},${s.y}`))
    expect(cells.size).toBe(sq.length)
    for (const s of sq) {
      expect([3, 5]).toContain(s.size)
      expect(s.x).toBeGreaterThanOrEqual(0)
      expect(s.x + s.size).toBeLessThanOrEqual(1440)
      expect(s.y + s.size).toBeLessThanOrEqual(900)
    }
  })

  it('is thinner behind the text column than at the edges', () => {
    const w = 1600
    const sq = layoutField(w, 1000)
    const centre = sq.filter((s) => s.x > w * 0.25 && s.x < w * 0.75).length
    const edges = sq.length - centre
    expect(centre).toBeLessThan(edges)
  })

  it('the same viewport gives the same field (no reshuffle on every resize back)', () => {
    expect(layoutField(1200, 800)).toEqual(layoutField(1200, 800))
  })

  it('throttles to ≤ 30 fps whatever the display refresh rate, and still animates', () => {
    expect(FIELD_FPS).toBeLessThanOrEqual(30)
    for (const hz of [60, 90, 120, 144, 240]) {
      const due = makeThrottle(FIELD_FPS)
      let ticks = 0
      for (let i = 0; i < hz * 10; i++) if (due(i * (1000 / hz))) ticks++
      expect(ticks, `${hz} Hz`).toBeLessThanOrEqual(FIELD_FPS * 10 + 1)
      expect(ticks, `${hz} Hz`).toBeGreaterThanOrEqual(FIELD_FPS * 10 * 0.6)
    }
  })

  it('twinkles in steps between .15 and .9, not smoothly', () => {
    const sq = { x: 0, y: 0, size: 3 as const, color: 0, dur: 4, delay: 0 }
    const seen = new Set<number>()
    for (let t = 0; t < 4; t += 0.01) seen.add(Math.round(twinkleAlpha(t, sq) * 1000))
    expect(seen.size).toBeLessThanOrEqual(8)
    expect(Math.min(...seen) / 1000).toBeCloseTo(0.15, 2)
    expect(Math.max(...seen) / 1000).toBeLessThanOrEqual(0.9)
  })
})
