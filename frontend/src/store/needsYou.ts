import { create } from 'zustand'
import { useApprovals } from './approvals'
import { usePasswords } from './passwords'
import { useClarify } from './clarify'
import { useBlocked } from './blocked'
import { useVerify } from './verify'
import { useConflicts } from './conflicts'

type Waiting = { project_id: string; count: number }

type WaitingState = {
  /** session id → how many prompts wait on the person there, for EVERY session of every project
   *  that has any. The server's own count (`_pending_prompts`), from /api/overview and the
   *  `session_needs_you` event. A session with none is absent. */
  bySession: Record<string, Waiting>
  /** Bumped by every event; `at[sid]` is the bump that last set `sid`. A snapshot fetched before an
   *  event must not undo it (`fromOverview`). */
  seq: number
  at: Record<string, number>
  set: (sessionId: string, projectId: string, count: number) => void
  /** Replace every count with the overview's, except those an event set after `since`. */
  fromOverview: (projects: { id: string; needs_you?: { session_id: string; count: number }[] }[], since: number) => void
  projectCount: (projectId: string) => number
}

const sumFor = (by: Record<string, Waiting>, projectId: string): number =>
  Object.values(by).reduce((n, w) => (w.project_id === projectId ? n + w.count : n), 0)

/**
 * Who needs you, across projects (Parallel C4). With several projects running, a session in a
 * project that is not open can be waiting on the person; this is where the frontend knows it. Kept
 * for every session, never only the listed project's — `session_needs_you` for a session of another
 * project used to be dropped because it was not in the sidebar's list.
 */
export const useWaiting = create<WaitingState>((set, get) => ({
  bySession: {},
  seq: 0,
  at: {},
  set: (sessionId, projectId, count) =>
    set((s) => {
      const seq = s.seq + 1
      const cur = s.bySession[sessionId]
      const at = { ...s.at, [sessionId]: seq }
      if (count > 0) {
        if (cur && cur.count === count && cur.project_id === projectId) return { seq, at }
        return { seq, at, bySession: { ...s.bySession, [sessionId]: { project_id: projectId, count } } }
      }
      if (!cur) return { seq, at }
      const { [sessionId]: _gone, ...rest } = s.bySession
      return { seq, at, bySession: rest }
    }),
  fromOverview: (projects, since) =>
    set((s) => {
      const next: Record<string, Waiting> = {}
      // What an event said after the snapshot was asked for is newer than the snapshot: keep it.
      for (const [sid, w] of Object.entries(s.bySession)) if ((s.at[sid] ?? 0) > since) next[sid] = w
      for (const p of projects) {
        for (const w of p.needs_you ?? []) {
          if ((s.at[w.session_id] ?? 0) > since || !(w.count > 0)) continue
          next[w.session_id] = { project_id: p.id, count: w.count }
        }
      }
      return { bySession: next }
    }),
  projectCount: (projectId) => sumFor(get().bySession, projectId),
}))

/** How many prompts wait on the person in one project — a number selector, so a project row
 *  re-renders only when its own count moves. */
export function useProjectNeedsYou(projectId: string): number {
  return useWaiting((s) => sumFor(s.bySession, projectId))
}

/** How many prompts wait on the person in every project but `except` — what a closed project
 *  switcher would otherwise hide. A number selector, like the one above. */
export function useOthersNeedYou(except: string | null): number {
  return useWaiting((s) => {
    let n = 0
    for (const w of Object.values(s.bySession)) if (w.project_id !== except && w.count > 0) n += w.count
    return n
  })
}

/**
 * Whether a prompt is really waiting on the person in this session: an approval, a sudo password, a
 * question, a verification escalation, a blocked task's decision card or a branch that did not land
 * (a conflict card, or a landing interrupted part-way).
 *
 * For the session ON SCREEN it is read off the prompt stores — App clears them on a switch and reads
 * them back for the new one, and live events are kept only for it. Blocked and branch-conflict cards
 * carry their session id and are matched on it.
 *
 * For every other session it is the server's own count of that session's open prompts (`useWaiting`,
 * from /api/overview and the `session_needs_you` event), so a session running in the background says
 * it waits for you (C4). Nothing is guessed: with no count from the server the answer is "no" — a
 * "needs you" that is not true is worse than none.
 *
 * Each read is a boolean selector, so a row re-renders only when its own answer flips — never for a
 * prompt text changing, and never for another session.
 */
export function useNeedsYou(sessionId: string, selected: boolean): boolean {
  const approval = useApprovals((s) => selected && s.pending.length > 0)
  const password = usePasswords((s) => selected && s.pending.length > 0)
  const question = useClarify((s) => selected && s.pending.length > 0)
  const escalation = useVerify((s) => selected && s.escalations.length > 0)
  const card = useBlocked((s) => selected && s.pending.some((b) => !b.session_id || b.session_id === sessionId))
  const conflict = useConflicts((s) => selected && s.pending.some((c) => !c.session_id || c.session_id === sessionId))
  const background = useWaiting((s) => !selected && (s.bySession[sessionId]?.count ?? 0) > 0)
  return approval || password || question || escalation || card || conflict || background
}
