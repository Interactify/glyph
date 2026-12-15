import { create } from 'zustand'
import { api } from '../lib/api'
import { useToasts } from './toasts'
import { useSessions } from './sessions'

// `session_id`: which session's question this is. Two sessions' task trees share task ids, and a
// card answered or restored on the wrong screen acts on the other session's task.
type Blocked = { id: string; task_id: string; title: string; feedback: string; session_id?: string }
type BlockedState = {
  pending: Blocked[]
  // When each card was last spoken about, and by which side. A read of the server's pending prompts
  // takes a round trip, and the world moves inside it: applied blind, the answer put back a card
  // that had been taken back or answered, and swallowed one that had just been raised. `mark()` is
  // taken before a read; `apply` then only speaks for what the read could know about.
  gone: Record<string, number>          // withdrawn, answered — it no longer stands
  seen: Record<string, number>          // raised live — the read did not know about it
  applied: number                       // the newest read applied: an older one never speaks over it
  mark: () => number
  add: (b: Blocked) => void
  withdraw: (id: string) => void
  resolve: (id: string, action: string, details?: string) => Promise<{ ok: boolean; error?: string }>
  apply: (sessionId: string, pending: any[], at: number, stillCurrent?: () => boolean) => void
  sync: (sessionId: string, stillCurrent?: () => boolean) => Promise<void>
  clear: () => void
}

let seq = 0
//: Enough to outlive any read in flight; card ids are uuids, so they never collide across sessions.
const STAMP_CAP = 400

function capped(stamps: Record<string, number>): Record<string, number> {
  const ids = Object.keys(stamps)
  if (ids.length <= STAMP_CAP) return stamps
  const keep = ids.sort((a, b) => stamps[a] - stamps[b]).slice(-STAMP_CAP)
  return Object.fromEntries(keep.map((id) => [id, stamps[id]]))
}

export const useBlocked = create<BlockedState>((set, get) => ({
  pending: [],
  gone: {},
  seen: {},
  applied: 0,
  // A ticket for one read: it says what the read may be applied against, and which of two reads is
  // the newer. Four places read the pending prompts (a session change, a run's end, Run plan, a
  // reconnect) and nothing orders the answers — the slower one used to land last and win.
  mark: () => ++seq,
  // The same task blocked again keeps its card id: shown again, not added twice. A card for a
  // session that is no longer the one on screen is dropped: a read started before the person
  // switched comes back after they did, and two trees share task ids.
  add: (b) => set((s) => {
    const current = useSessions.getState().selectedId
    if (b.session_id && current && b.session_id !== current) return s
    // A live event is the newest word on this card: if it stopped standing before, it stands now.
    const { [b.id]: _dropped, ...gone } = s.gone
    return { pending: [...s.pending.filter((p) => p.id !== b.id), b], gone,
             seen: capped({ ...s.seen, [b.id]: ++seq }) }
  }),
  // The task got there on its own (a later round passed it): its card is no longer a question.
  withdraw: (id) => set((s) => ({ pending: s.pending.filter((p) => p.id !== id),
                                  gone: capped({ ...s.gone, [id]: ++seq }) })),
  // One read of the server's pending prompts, applied: its cards, minus any that stopped standing
  // since it was issued, plus any raised since — which it could not have known about.
  apply: (sessionId, pending, at, stillCurrent) => {
    if (stillCurrent && !stillCurrent()) return
    if (at < get().applied) return          // an older read: everything it knows is already stale
    set((s) => {
      const read = (pending || [])
        .filter((p: any) => p.type === 'blocked_task' && !(s.gone[p.id] > at))
        .map((p: any) => ({
          id: p.id, task_id: p.task_id, title: p.title ?? '', feedback: p.feedback ?? '',
          session_id: p.session_id ?? sessionId,
        }))
      const inRead = new Set(read.map((c) => c.id))
      const newer = s.pending.filter((p) => !inRead.has(p.id) && (s.seen[p.id] ?? 0) > at)
      return { pending: [...read, ...newer], applied: at }
    })
  },
  resolve: async (id, action, details = '') => {
    const card = get().pending.find((p) => p.id === id)
    // Answered is answered, from this moment: a read issued before it put the card straight back.
    set((s) => ({ pending: s.pending.filter((p) => p.id !== id),
                  gone: capped({ ...s.gone, [id]: ++seq }) }))
    const res = await api.resolveBlockedTask(id, action, details)
    if (res && res.ok === false) {
      // Refused: said, not swallowed. The card comes back only when the server still holds the
      // question (`kept`) — putting back one it has forgotten left a card no click could answer.
      useToasts.getState().push(res.error || 'That decision could not be applied', 'error')
      const current = useSessions.getState().selectedId
      if (card && res.kept && (!card.session_id || card.session_id === current)) {
        set((s) => {
          const { [id]: _unanswered, ...gone } = s.gone
          return { pending: [...s.pending.filter((p) => p.id !== id), card], gone,
                   seen: capped({ ...s.seen, [id]: ++seq }) }
        })
      }
    }
    return res ?? { ok: true }
  },
  // What the server still has a question about, as the list — not a guess. Cards outlive the run
  // that raised them (nothing awaits them), so clearing them on a run's end, or on Run plan, took
  // away questions whose tasks were still blocked; and a restart forgets cards the screen still shows.
  sync: async (sessionId, stillCurrent) => {
    const at = get().mark()
    try {
      const { pending } = await api.getPending(sessionId)
      get().apply(sessionId, pending, at, stillCurrent)
    } catch {
      /* a failed read is not a reason to throw away the cards on screen */
    }
  },
  // The stamps are NOT cleared with the cards: a read issued before a session change can still land
  // after it, and it is the stamps that tell it what it no longer speaks for.
  clear: () => set({ pending: [] }),
}))
