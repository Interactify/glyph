/**
 * One render per animation frame while a run streams (redesign A3 Task 4).
 *
 * A fast local model sends ~600 tokens a second, each its own WebSocket message, and each message
 * used to be its own store update — its own render of the whole conversation. Events are queued
 * here instead and handed on together, in arrival order, once per animation frame.
 *
 * Three exceptions, each applied at once — and each flushes what is already queued first, in the
 * same call, so nothing overtakes anything:
 *   - an event that needs the person (`urgent`): a question, an approval, a password, a blocked task,
 *     a rejected verification, a run that failed. A frame is ~16 ms; a prompt must not wait on one.
 *   - a hidden tab: requestAnimationFrame does not run in a background tab, and a run left
 *     streaming there must not pile up an hour of events to replay on return.
 *   - no requestAnimationFrame at all.
 * A tab that goes hidden with events still queued hands them on at that moment.
 *
 * And the frame is not the only clock: beside every frame asked for runs a FALLBACK_MS timer, and
 * whichever fires first flushes (and withdraws the other). Electron's window is created with
 * backgroundThrottling off, which also keeps `document.hidden` false when it is minimised — so the
 * hidden-tab escape never fires there, and a minimised window may produce no frames. Without the
 * timer, "Done" (its chime and desktop notification, the very things meant for someone away) waited
 * for the window to come back (A3 final review I4).
 */
export type FrameBatcher<E> = {
  /** Queue one event (or apply it now, see above). */
  push: (e: E) => void
  /** Hand on everything queued, now. The frame callback is exactly this. */
  flush: () => void
  /** Flush, stop listening, and forget this batcher. */
  dispose: () => void
}

/** How long a queued event may wait when no animation frame comes. */
export const FALLBACK_MS = 250

const live = new Set<FrameBatcher<never>>()

const tabHidden = () => typeof document !== 'undefined' && document.hidden === true

export function createFrameBatcher<E>(apply: (events: E[]) => void, urgent: (e: E) => boolean = () => false): FrameBatcher<E> {
  let queue: E[] = []
  let frame: number | null = null
  let timer: ReturnType<typeof setTimeout> | null = null

  const flush = () => {
    if (frame !== null) {
      // Read at call time, like requestAnimationFrame below, so a test's (or a browser's) own
      // frame clock is the one used.
      if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(frame)
      frame = null
    }
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
    if (queue.length === 0) return
    const batch = queue
    queue = []
    apply(batch)
  }

  const onVisibility = () => { if (tabHidden()) flush() }
  if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisibility)

  const batcher: FrameBatcher<E> = {
    push: (e) => {
      queue.push(e)
      if (urgent(e) || tabHidden() || typeof requestAnimationFrame !== 'function') {
        flush()
        return
      }
      if (frame === null) {
        frame = requestAnimationFrame(() => {
          frame = null
          flush()
        })
        timer = setTimeout(() => {
          timer = null
          flush()
        }, FALLBACK_MS)
      }
    },
    flush,
    dispose: () => {
      flush()
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisibility)
      live.delete(batcher as FrameBatcher<never>)
    },
  }
  live.add(batcher as FrameBatcher<never>)
  return batcher
}

/** Hand on every live batcher's queue now — what the next animation frame would do. The session
 *  store calls it before every local write, so what the person does never overtakes what the server
 *  sent before it; tests call it through `flushFrames` (src/test/flushFrames.ts). A flush from
 *  inside a flush finds that batcher's queue already taken and does nothing. */
export function flushAllBatchers(): void {
  for (const b of [...live]) b.flush()
}
