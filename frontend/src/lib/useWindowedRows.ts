import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'

/**
 * Long lists without a virtualisation library (redesign A3, Task 3). A 5,000-row session mounted
 * every row on open; now a list mounts one page — the rows nearest where the person is looking —
 * and the next page when they scroll toward it. Rows that are mounted but off-screen cost no layout
 * or paint either: each carries `content-visibility: auto` (the g-cv-line / g-cv-block classes).
 *
 * Nothing here pages the network: /api/sessions/{id}/messages returns the whole history in one
 * read, so the rows are already in memory and only their rendering is windowed.
 */
export const ROW_PAGE = 150

/** Where the scroller has to sit after a page was put ABOVE what the person is reading, so that the
 *  row they were looking at stays at the same place on the screen: everything above it grew by the
 *  new page's height, and so does the offset. Not left to CSS `overflow-anchor` alone — Safari only
 *  recently gained it, and it does nothing when the scroller sits at the very top, which is exactly
 *  where a scroll-up that loads a page is. Absolute, not `+=`: where the browser's own anchoring has
 *  already moved the scroller, this lands on the same value instead of moving it twice. */
export function anchoredScrollTop(before: { height: number; top: number }, heightNow: number): number {
  return before.top + (heightNow - before.height)
}

/** Watches a sentinel element and calls `onHit` when it comes into view. The observer is re-made
 *  whenever `deps` change, and a new observer always reports once: a page that was too short to push
 *  the sentinel out of view loads the next one instead of waiting for a scroll that cannot happen. */
function useSentinel(
  onHit: () => void,
  deps: unknown[],
  opts: { root?: RefObject<HTMLElement | null>; rootMargin?: string; enabled: boolean },
) {
  const sentinelRef = useRef<HTMLDivElement | null>(null)
  const hit = useRef(onHit)
  hit.current = onHit
  useEffect(() => {
    const node = sentinelRef.current
    // jsdom and very old engines have no observer; the sentinel's own button still loads a page.
    if (!opts.enabled || !node || typeof IntersectionObserver === 'undefined') return
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) hit.current()
    }, { root: opts.root?.current ?? null, rootMargin: opts.rootMargin ?? '0px' })
    io.observe(node)
    return () => io.disconnect()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opts.enabled, ...deps])
  return sentinelRef
}

/**
 * A chronological list read from the bottom (the conversation): mount the last `page` rows, and put
 * the previous page above them when the person scrolls up to the top sentinel, keeping the row they
 * were reading where it was.
 *
 * The window is held as the KEY of its first row, not an index or a count from the end. New rows
 * arriving at the bottom (a run streaming tool rows) then grow the window instead of sliding it —
 * a slide unmounts a row above the person every time one arrives below, and the page they were
 * reading jumps. A key that is gone (the list was truncated for an edit, or replaced by a fresh
 * read of history) falls back to the last page.
 */
export function useTailWindow<T>(
  rows: readonly T[],
  keyOf: (row: T) => string,
  resetKey: unknown,
  opts: { scrollerRef: RefObject<HTMLElement | null>; canLoad?: () => boolean; page?: number },
) {
  const page = opts.page ?? ROW_PAGE
  const lastPage = (list: readonly T[]) => (list.length ? keyOf(list[Math.max(0, list.length - page)]) : null)
  const [anchor, setAnchor] = useState<{ reset: unknown; key: string | null }>(
    () => ({ reset: resetKey, key: lastPage(rows) }))
  const hint = useRef(0)

  let start = -1
  if (anchor.reset === resetKey && anchor.key !== null) {
    // The anchor almost never moves, so where it was last time is checked before a search.
    const at = hint.current
    start = at < rows.length && keyOf(rows[at]) === anchor.key
      ? at : rows.findIndex((r) => keyOf(r) === anchor.key)
  }
  if (start < 0) {
    start = Math.max(0, rows.length - page)
    const key = lastPage(rows)
    // Adjusting state during render (React's documented pattern): React re-renders at once, before
    // anything is committed, and the second pass finds the anchor.
    if (anchor.reset !== resetKey || anchor.key !== key) setAnchor({ reset: resetKey, key })
  }
  hint.current = start

  const before = useRef<{ height: number; top: number } | null>(null)
  const latest = useRef({ rows, start, resetKey, keyOf })
  latest.current = { rows, start, resetKey, keyOf }
  /** Put `count` more rows above the window (all of them when Infinity), keeping the reader's row. */
  const grow = useCallback((count: number) => {
    const { rows: list, start: from, resetKey: reset, keyOf: key } = latest.current
    if (from <= 0) return
    const el = opts.scrollerRef.current
    before.current = el ? { height: el.scrollHeight, top: el.scrollTop } : null
    setAnchor({ reset, key: key(list[Math.max(0, from - count)]) })
  }, [opts.scrollerRef])
  const loadOlder = useCallback(() => grow(page), [grow, page])
  // Every earlier row, on the person's say-so: the browser's find-in-page only searches what is
  // mounted, so ⌘F across a whole long session needs it all in the DOM (A3 final review M5).
  const loadAll = useCallback(() => grow(Number.POSITIVE_INFINITY), [grow])

  // Before paint: the page is in the DOM, the person has not seen it yet.
  useLayoutEffect(() => {
    const snap = before.current
    if (!snap) return
    before.current = null
    const el = opts.scrollerRef.current
    if (el) el.scrollTop = anchoredScrollTop(snap, el.scrollHeight)
  }, [start, opts.scrollerRef])

  const canLoad = useRef(opts.canLoad)
  canLoad.current = opts.canLoad
  const hasOlder = start > 0
  const sentinelRef = useSentinel(
    () => { if (canLoad.current?.() ?? true) loadOlder() },
    [start, resetKey],
    // Ahead of the person: the page is in place before they reach the top.
    { root: opts.scrollerRef, rootMargin: '600px 0px 0px 0px', enabled: hasOlder },
  )

  return { start, hasOlder, loadOlder, loadAll, sentinelRef }
}

/**
 * A list read from the top, newest first (the activity lists): mount the first `page` rows, and the
 * next page below them when the person scrolls down to the sentinel. Adding below moves nothing the
 * person is looking at, so there is no scroll position to keep.
 */
export function useHeadWindow(length: number, resetKey: unknown, page = ROW_PAGE) {
  const [win, setWin] = useState({ reset: resetKey, limit: page })
  let limit = win.limit
  if (win.reset !== resetKey) {
    limit = page
    setWin({ reset: resetKey, limit })
  }
  const loadMore = useCallback(() => setWin((w) => ({ ...w, limit: w.limit + page })), [page])
  const hasMore = length > limit
  const sentinelRef = useSentinel(loadMore, [limit, resetKey], { enabled: hasMore })
  return { limit, hasMore, loadMore, sentinelRef }
}
