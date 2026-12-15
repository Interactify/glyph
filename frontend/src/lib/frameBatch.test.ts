// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createFrameBatcher, flushAllBatchers, type FrameBatcher } from './frameBatch'
import { flushFrames } from '../test/flushFrames'

// A manual frame clock: a callback asked for runs when the test says a frame passed.
let frames = new Map<number, FrameRequestCallback>()
let nextFrame = 0
function frame() {
  const due = [...frames.values()]
  frames = new Map()
  for (const cb of due) cb(0)
}
let hidden = false

type Ev = { n: number; urgent?: boolean }
let applied: Ev[][] = []
let made: FrameBatcher<Ev>[] = []
const make = () => {
  const b = createFrameBatcher<Ev>((batch) => { applied.push(batch) }, (e) => !!e.urgent)
  made.push(b)
  return b
}
const ns = (batch: Ev[]) => batch.map((e) => e.n)

beforeEach(() => {
  frames = new Map()
  nextFrame = 0
  applied = []
  made = []
  hidden = false
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.set(++nextFrame, cb); return nextFrame })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id) })
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
})

afterEach(() => {
  for (const b of made) b.dispose()
  vi.unstubAllGlobals()
})

describe('one batch per animation frame', () => {
  it('holds events until the frame, then hands them on together, in order', () => {
    const b = make()
    for (let n = 1; n <= 5; n++) b.push({ n })
    expect(applied).toEqual([])
    expect(frames.size).toBe(1)  // one frame asked for, not one per event
    frame()
    expect(applied.map(ns)).toEqual([[1, 2, 3, 4, 5]])
  })

  it('asks for the next frame only once something new arrives', () => {
    const b = make()
    b.push({ n: 1 })
    frame()
    frame()
    expect(applied.map(ns)).toEqual([[1]])
    expect(frames.size).toBe(0)
    b.push({ n: 2 })
    b.push({ n: 3 })
    frame()
    expect(applied.map(ns)).toEqual([[1], [2, 3]])
  })

  it('applies an event that needs the person at once, with everything queued before it', () => {
    const b = make()
    b.push({ n: 1 })
    b.push({ n: 2 })
    b.push({ n: 3, urgent: true })
    // Before any frame: the prompt is on screen, and nothing overtook it.
    expect(applied.map(ns)).toEqual([[1, 2, 3]])
    expect(frames.size).toBe(0)  // the frame it no longer needs was given back
    b.push({ n: 4 })
    frame()
    expect(applied.map(ns)).toEqual([[1, 2, 3], [4]])
  })

  it('applies at once in a hidden tab, where no frame would ever come', () => {
    const b = make()
    hidden = true
    b.push({ n: 1 })
    b.push({ n: 2 })
    expect(applied.map(ns)).toEqual([[1], [2]])
    expect(frames.size).toBe(0)
  })

  it('hands on what is queued the moment the tab goes hidden', () => {
    const b = make()
    b.push({ n: 1 })
    b.push({ n: 2 })
    hidden = true
    document.dispatchEvent(new Event('visibilitychange'))
    expect(applied.map(ns)).toEqual([[1, 2]])
    frame()  // the frame it had asked for does nothing more
    expect(applied.map(ns)).toEqual([[1, 2]])
  })

  it('applies at once where there is no requestAnimationFrame', () => {
    vi.stubGlobal('requestAnimationFrame', undefined)
    const b = make()
    b.push({ n: 1 })
    expect(applied.map(ns)).toEqual([[1]])
  })

  it('hands on what is queued when disposed, and then stops listening', () => {
    const b = make()
    b.push({ n: 1 })
    b.dispose()
    expect(applied.map(ns)).toEqual([[1]])
    hidden = true
    document.dispatchEvent(new Event('visibilitychange'))
    flushAllBatchers()
    expect(applied.map(ns)).toEqual([[1]])
  })

  it('flushFrames runs what the frame runs, for every live batcher', () => {
    const b1 = make()
    const b2 = make()
    b1.push({ n: 1 })
    b2.push({ n: 2 })
    flushFrames()
    expect(applied.map(ns)).toEqual([[1], [2]])
    expect(frames.size).toBe(0)
  })
})

// A3 final review I4: the frame is not the only clock. Electron's window runs with
// backgroundThrottling off, which also keeps `document.hidden` false when it is minimised — and a
// minimised window may produce no frames. With nothing else to flush the queue, "Done" (its chime,
// its desktop notification) waited for the window to come back, with the whole backlog behind it.
describe('when no frame comes', () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }) })
  afterEach(() => { vi.useRealTimers() })

  it('a timer hands the queue on within 250 ms', () => {
    const b = make()
    b.push({ n: 1 })
    b.push({ n: 2 })
    vi.advanceTimersByTime(249)
    expect(applied).toEqual([])
    vi.advanceTimersByTime(1)
    expect(applied.map(ns)).toEqual([[1, 2]])
    expect(frames.size).toBe(0)  // the frame it had asked for is withdrawn, and runs nothing
  })

  it('a frame that does come first withdraws the timer: one batch, never two', () => {
    const b = make()
    b.push({ n: 1 })
    frame()
    vi.advanceTimersByTime(1000)
    expect(applied.map(ns)).toEqual([[1]])
    expect(vi.getTimerCount()).toBe(0)
  })

  it('an urgent event or dispose withdraws the timer too', () => {
    const b = make()
    b.push({ n: 1 })
    b.push({ n: 2, urgent: true })
    expect(vi.getTimerCount()).toBe(0)
    b.push({ n: 3 })
    b.dispose()
    expect(vi.getTimerCount()).toBe(0)
    expect(applied.map(ns)).toEqual([[1, 2], [3]])
  })
})
