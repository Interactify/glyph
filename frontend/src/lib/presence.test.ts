import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { start } from './presence'

let state: DocumentVisibilityState = 'visible'
let focused = true
const setVis = (v: DocumentVisibilityState) => {
  state = v
  document.dispatchEvent(new Event('visibilitychange'))
}

describe('presence', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    state = 'visible'
    focused = true
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
    document.hasFocus = () => focused
  })
  afterEach(() => vi.useRealTimers())

  it('posts at once and every 20 s while visible', () => {
    const post = vi.fn().mockResolvedValue(undefined)
    const stop = start(() => 's1', post)
    expect(post).toHaveBeenCalledWith('s1', true, undefined)
    vi.advanceTimersByTime(20_000)
    expect(post).toHaveBeenCalledTimes(2)
    stop()
  })
  it('posts visible:false when the tab hides', () => {
    const post = vi.fn().mockResolvedValue(undefined)
    const stop = start(() => 's1', post)
    setVis('hidden')
    expect(post).toHaveBeenLastCalledWith('s1', false, { keepalive: true })
    vi.advanceTimersByTime(40_000)
    expect(post).toHaveBeenCalledTimes(2)
    stop()
  })
  it('does not post with no selected session', () => {
    const post = vi.fn().mockResolvedValue(undefined)
    const stop = start(() => null, post)
    vi.advanceTimersByTime(60_000)
    expect(post).not.toHaveBeenCalled()
    stop()
  })
  it('clears the previous session when the selection moves', () => {
    const post = vi.fn().mockResolvedValue(undefined)
    let sel = 's1'
    const stop = start(() => sel, post)
    sel = 's2'
    vi.advanceTimersByTime(20_000)
    expect(post).toHaveBeenCalledWith('s1', false, { keepalive: true })
    expect(post).toHaveBeenLastCalledWith('s2', true, undefined)
    stop()
  })
  it('reports hidden with keepalive on pagehide', () => {
    const post = vi.fn().mockResolvedValue(undefined)
    const stop = start(() => 's1', post)
    window.dispatchEvent(new Event('pagehide'))
    expect(post).toHaveBeenLastCalledWith('s1', false, { keepalive: true })
    stop()
  })
  it('reports the swap at once when the selection moves', () => {
    const post = vi.fn().mockResolvedValue(undefined)
    let sel = 's1'
    let fire = () => {}
    const stop = start(() => sel, post, (cb) => { fire = cb; return () => {} })
    sel = 's2'
    fire()
    expect(post).toHaveBeenCalledWith('s1', false, { keepalive: true })
    expect(post).toHaveBeenLastCalledWith('s2', true, undefined)
    stop()
  })
  it('stop clears the timers', () => {
    const post = vi.fn().mockResolvedValue(undefined)
    start(() => 's1', post)()
    post.mockClear()
    vi.advanceTimersByTime(60_000)
    setVis('hidden')
    expect(post).not.toHaveBeenCalled()
  })
  it('a blurred but visible window posts hidden and no visible beat', () => {
    const post = vi.fn().mockResolvedValue(undefined)
    const stop = start(() => 's1', post)
    focused = false
    window.dispatchEvent(new Event('blur'))
    expect(post).toHaveBeenLastCalledWith('s1', false, { keepalive: true })
    post.mockClear()
    vi.advanceTimersByTime(60_000)
    expect(post).not.toHaveBeenCalled()
    focused = true
    window.dispatchEvent(new Event('focus'))
    expect(post).toHaveBeenLastCalledWith('s1', true, undefined)
    stop()
  })
  it('does not report visible at start when the window has no focus', () => {
    focused = false
    const post = vi.fn().mockResolvedValue(undefined)
    const stop = start(() => 's1', post)
    expect(post).not.toHaveBeenCalled()
    stop()
  })
})
