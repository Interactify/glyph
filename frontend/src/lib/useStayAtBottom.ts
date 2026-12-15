import { useEffect, type RefObject } from 'react'

// Within this distance of the end a scroller counts as "at the bottom" — the same 120 px the
// conversation uses to decide whether to follow new output.
const NEAR = 120

/**
 * Keep a scroller that was at the bottom at the bottom when the SCROLLER itself changes size.
 *
 * usePinToBottom watches the list growing; this watches the box shrinking. The running-now strip and
 * its drawer sit below the conversation and take their height from it: the scroller gets shorter,
 * its scrollTop stays, so the newest rows drop out of view — and the distance from the end is then
 * past the follow threshold, so new output stopped being followed too.
 *
 * Whether it was at the bottom is measured against the box as it was BEFORE the resize (its last
 * known height), never the resized one — and never assumed: a person who has scrolled up is left
 * exactly where they are.
 */
export function useStayAtBottom(scrollerRef: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const el = scrollerRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    let height = el.clientHeight
    const onScroll = () => { height = el.clientHeight }
    el.addEventListener('scroll', onScroll, { passive: true })
    const ro = new ResizeObserver(() => {
      const before = el.scrollHeight - el.scrollTop - height
      if (el.clientHeight !== height && before < NEAR) el.scrollTop = el.scrollHeight
      height = el.clientHeight
    })
    ro.observe(el)
    return () => { ro.disconnect(); el.removeEventListener('scroll', onScroll) }
  }, [scrollerRef])
}
