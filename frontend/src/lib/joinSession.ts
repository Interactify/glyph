import type { JoinSnapshot, TimelineItem } from './api'

export type JoinDeps = {
  api: {
    joinSession: (sid: string, signal?: AbortSignal) => Promise<JoinSnapshot>
    getTimeline: (sid: string) => Promise<TimelineItem[]>
  }
  store: {
    beginJoin: (sid: string) => void
    join: (sid: string, j: JoinSnapshot) => void
    cancelJoin: (sid: string) => void
    rehydrate: (sid: string, items: TimelineItem[]) => void
  }
  /** How long a /live read may hang before it is given up; the store holds the session's socket
   *  events for the whole time, so an unbounded read would freeze the conversation. */
  timeoutMs?: number
}

/** Joins a session: hold its socket events, read /live, apply. One join per session at a time —
 *  an overlapping one waits for the first, so the later join's buffer never wipes events that
 *  arrived between them. A failed or hung read falls back to the plain timeline. */
export function createJoiner(deps: JoinDeps): (sid: string) => Promise<void> {
  const inFlight = new Map<string, Promise<void>>()
  const run = async (sid: string) => {
    const { api, store } = deps
    store.beginJoin(sid)
    const ctl = new AbortController()
    const timer = setTimeout(() => ctl.abort(), deps.timeoutMs ?? 10_000)
    try {
      store.join(sid, await api.joinSession(sid, ctl.signal))
    } catch {
      // An older server without /live, a failed or hung read: what the timeline alone can show,
      // and the held events released, exactly as before the join existed.
      store.cancelJoin(sid)
      try { store.rehydrate(sid, await api.getTimeline(sid)) } catch { /* nothing more to show */ }
    } finally {
      clearTimeout(timer)
    }
  }
  return (sid) => {
    // Chain on a settled promise and never hand a rejection back: one throwing store call must
    // neither wedge this session's later joins nor surface as an unhandled rejection in App.
    const prev = inFlight.get(sid) ?? Promise.resolve()
    const next: Promise<void> = prev
      .then(() => run(sid))
      .catch((e) => { console.error('join failed', sid, e) })
      .finally(() => { if (inFlight.get(sid) === next) inFlight.delete(sid) })
    inFlight.set(sid, next)
    return next
  }
}
