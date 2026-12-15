import { useEffect, useMemo, useRef, type RefObject } from 'react'

/**
 * Keep a scroller at the bottom while its list settles, until the person scrolls up themselves.
 *
 * Opening a long session jumps to the newest message — but the rows carry `content-visibility: auto`
 * with a `contain-intrinsic-size` estimate, and the jump runs against those estimates. The rows then
 * lay out at their real heights, the list grows, and the jump is left behind: measured on a real
 * browser with 400 messages, the open landed ~1,770 px above the bottom (A3 visual check V3).
 *
 * While held, every change in the LIST's size (a ResizeObserver, so nothing is read per frame) puts
 * the scroller back at the bottom. The hold ends the moment the person does anything in the scroller
 * — a wheel upward, a touch drag, a press (its scrollbar, or a row they open), a key or focus moving
 * into it (a row opened from the keyboard grows the list too, and must not be scrolled away from) —
 * and nothing here ever scrolls a person who has let go. A scroll EVENT is deliberately not the signal:
 * the browser's own scroll anchoring fires those while rows above the viewport lay out.
 */
export function usePinToBottom(
  scrollerRef: RefObject<HTMLElement | null>,
  listRef: RefObject<HTMLElement | null>,
): { hold: () => void; release: () => void } {
  const held = useRef(false)
  const pin = useMemo(() => ({
    hold: () => { held.current = true },
    release: () => { held.current = false },
  }), [])

  useEffect(() => {
    const scroller = scrollerRef.current
    const list = listRef.current
    if (!scroller || !list) return
    const release = () => { held.current = false }
    const onWheel = (e: WheelEvent) => { if (e.deltaY < 0) release() }
    scroller.addEventListener('wheel', onWheel, { passive: true })
    scroller.addEventListener('touchmove', release, { passive: true })
    scroller.addEventListener('pointerdown', release)
    scroller.addEventListener('keydown', release)
    scroller.addEventListener('focusin', release)
    // jsdom and very old engines have no ResizeObserver: the open's own jump is all they get.
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (held.current) scroller.scrollTop = scroller.scrollHeight
    })
    ro?.observe(list)
    return () => {
      ro?.disconnect()
      scroller.removeEventListener('wheel', onWheel)
      scroller.removeEventListener('touchmove', release)
      scroller.removeEventListener('pointerdown', release)
      scroller.removeEventListener('keydown', release)
      scroller.removeEventListener('focusin', release)
    }
  }, [scrollerRef, listRef])

  return pin
}
