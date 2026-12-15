import { useCallback, useLayoutEffect, useRef } from 'react'

/**
 * A handler whose identity never changes, that always runs the latest closure it was given.
 *
 * App's handlers (send, edit, regenerate, branch…) read App's current state, so they are new
 * closures on every App render — and handed to the memoised conversation as new props, every App
 * render (a composer choice, the rail, ANOTHER session's status) re-rendered every row of the
 * conversation on screen. A handler is only ever called from an event, never during render, so
 * reading the latest one through a ref is always current by the time it can be called.
 */
export function useStableHandler<A extends unknown[], R>(fn: (...args: A) => R): (...args: A) => R {
  const ref = useRef(fn)
  useLayoutEffect(() => {
    ref.current = fn
  })
  return useCallback((...args: A) => ref.current(...args), [])
}
