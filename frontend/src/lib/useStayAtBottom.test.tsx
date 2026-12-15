// @vitest-environment jsdom
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, fireEvent, act } from '@testing-library/react'
import { useRef } from 'react'
import { useStayAtBottom } from './useStayAtBottom'

// The running-now strip and its drawer take height from the scroller beside them: the scroller
// shrinks, its scrollTop stays, and the newest rows go out of view — and since the distance from the
// bottom then exceeds the "follow new output" threshold, nothing scrolls back.
let fire: () => void = () => {}
class FakeRO {
  constructor(cb: () => void) { fire = cb }
  observe() {}
  disconnect() {}
}

function Pane() {
  const ref = useRef<HTMLDivElement>(null)
  useStayAtBottom(ref)
  return <div ref={ref} data-testid="scroller" />
}

function sized(el: HTMLElement, box: { scrollHeight: number; clientHeight: number; scrollTop: number }) {
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => box.scrollHeight })
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => box.clientHeight })
  Object.defineProperty(el, 'scrollTop', { configurable: true, get: () => box.scrollTop, set: (v) => { box.scrollTop = v } })
}

beforeEach(() => { vi.stubGlobal('ResizeObserver', FakeRO) })
afterEach(() => { vi.unstubAllGlobals() })

describe('useStayAtBottom', () => {
  it('a scroller at the bottom stays there when it shrinks', () => {
    const { getByTestId } = render(<Pane />)
    const box = { scrollHeight: 3000, clientHeight: 800, scrollTop: 2200 }
    sized(getByTestId('scroller'), box)
    fireEvent.scroll(getByTestId('scroller'))
    box.clientHeight = 400                // the drawer opened below it
    act(() => fire())
    expect(box.scrollTop).toBe(3000)
  })

  it('a person reading further up is not moved', () => {
    const { getByTestId } = render(<Pane />)
    const box = { scrollHeight: 3000, clientHeight: 800, scrollTop: 900 }
    sized(getByTestId('scroller'), box)
    fireEvent.scroll(getByTestId('scroller'))
    box.clientHeight = 400
    act(() => fire())
    expect(box.scrollTop).toBe(900)
  })
})

describe('useStayAtBottom — only its own size counts', () => {
  it('a resize report with no change of height moves nothing', () => {
    const { getByTestId } = render(<Pane />)
    const box = { scrollHeight: 3000, clientHeight: 800, scrollTop: 2190 }
    sized(getByTestId('scroller'), box)
    fireEvent.scroll(getByTestId('scroller'))
    act(() => fire())
    expect(box.scrollTop).toBe(2190)
  })
})
