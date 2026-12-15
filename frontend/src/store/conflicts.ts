import { create } from 'zustand'
import { api } from '../lib/api'
import { useToasts } from './toasts'
import { useSessions } from './sessions'

// A writing sub-agent's branch that did not land: it conflicts with work that landed before it, or
// something else stopped it (`kind`, worded for the person in `reason`). The branch is kept; the
// card asks what to do with it. Nothing waits on the answer.
export type BranchConflict = {
  id: string
  session_id?: string
  delegation_id: string
  task?: string
  branch: string
  files: string[]
  kind?: string
  reason?: string
  // The branch of the checkout it was to land on. "Try landing it again" lands there or not at all.
  onto?: string
  // A landing cut short part-way (kind "interrupted" / "unfinished"): the exact commands to settle
  // it by hand, which Glyph never runs. "#" lines say what the next ones do.
  commands?: string[]
}
export type ConflictAction = 'keep' | 'retry' | 'discard'

type ConflictsState = {
  pending: BranchConflict[]
  // A card whose Retry or Discard is on its way: its buttons wait, and say so.
  busy: Record<string, ConflictAction>
  // When each card was last spoken about, as the blocked cards keep it (store/blocked.ts): a read
  // of the pending prompts takes a round trip, and a card raised or answered inside it must not be
  // dropped or brought back by it.
  gone: Record<string, number>
  seen: Record<string, number>
  applied: number
  mark: () => number
  add: (c: BranchConflict) => void
  withdraw: (id: string) => void
  resolve: (id: string, action: ConflictAction) => Promise<void>
  apply: (sessionId: string, pending: any[], at?: number) => void
  clear: () => void
}

let seq = 0

function fromPrompt(p: any, sessionId: string): BranchConflict {
  return {
    id: p.id, session_id: p.session_id ?? sessionId, delegation_id: p.delegation_id ?? '',
    task: p.task ?? '', branch: p.branch, files: p.files ?? [],
    ...(p.kind ? { kind: p.kind } : {}), ...(p.reason ? { reason: p.reason } : {}),
    ...(p.onto ? { onto: p.onto } : {}),
    ...(p.commands?.length ? { commands: p.commands } : {}),
  }
}

export const useConflicts = create<ConflictsState>((set, get) => ({
  pending: [],
  busy: {},
  gone: {},
  seen: {},
  applied: 0,
  mark: () => ++seq,
  // The same card raised again (a retry that still does not land, with what stops it now) replaces
  // itself. Another session's card is not this screen's question.
  add: (c) => set((s) => {
    const current = useSessions.getState().selectedId
    if (c.session_id && current && c.session_id !== current) return s
    const { [c.id]: _dropped, ...gone } = s.gone
    return { pending: [...s.pending.filter((p) => p.id !== c.id), c], gone,
             seen: { ...s.seen, [c.id]: ++seq } }
  }),
  withdraw: (id) => set((s) => {
    const { [id]: _b, ...busy } = s.busy
    return { pending: s.pending.filter((p) => p.id !== id), busy, gone: { ...s.gone, [id]: ++seq } }
  }),
  resolve: async (id, action) => {
    const toast = useToasts.getState().push
    if (get().busy[id]) return                       // one at a time: a second click queued nothing
    set((s) => ({ busy: { ...s.busy, [id]: action } }))
    const done = () => set((s) => { const { [id]: _b, ...busy } = s.busy; return { busy } })
    let res: Awaited<ReturnType<typeof api.resolveBranchConflict>> | undefined
    try {
      res = await api.resolveBranchConflict(id, action)
    } catch {
      done()
      toast('Could not reach Glyph — the card is unchanged', 'error')
      return
    }
    done()
    if (res?.ok && res.resolved) {
      get().withdraw(id)
      toast(res.note || 'Done', 'success')
    } else if (res?.ok) {
      // Tried again and it still does not land: the card stands, with what stops it now.
      const card = get().pending.find((p) => p.id === id)
      if (card) get().add({ ...card, files: res.files ?? card.files,
                            // what stops it now, with ITS commands (none: an earlier landing's are stale)
                            ...(res.kind ? { kind: res.kind, commands: res.commands ?? [] } : {}),
                            ...(res.reason ? { reason: res.reason } : {}) })
      toast(res.note || 'It still did not land', 'info')
    } else {
      // Refused (busy: a run is using git — try again when it finishes): said, not swallowed. The
      // card stays only while the server still holds it.
      if (!res?.kept) get().withdraw(id)
      toast(res?.error || 'That could not be done', 'error')
    }
  },
  // A read of the pending prompts: its conflict cards, minus any answered since it was issued,
  // plus any raised since — which it could not have known about. An older read never speaks over
  // a newer one. Without a ticket (`at`) the read is taken as the newest word.
  apply: (sessionId, pending, at) => {
    const ticket = at ?? get().mark()
    if (ticket < get().applied) return
    set((s) => {
      const read = (pending || [])
        .filter((p: any) => p.type === 'branch_conflict' && !(s.gone[p.id] > ticket))
        .map((p: any) => fromPrompt(p, sessionId))
      const inRead = new Set(read.map((c) => c.id))
      const newer = s.pending.filter((p) => !inRead.has(p.id) && (s.seen[p.id] ?? 0) > ticket)
      return { pending: [...read, ...newer], applied: ticket }
    })
  },
  clear: () => set({ pending: [], busy: {} }),
}))
