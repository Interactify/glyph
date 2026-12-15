import { create } from 'zustand'
import { api } from '../lib/api'

// incomplete: the verifier ended without a verdict — not approved, and not a rejection either.
export type VerifyReport = { ok: boolean; report: string; incomplete?: boolean }
export type EscalationDecision = 'override' | 'retry' | 'stop'
export type Escalation = { id: string; feedback: string; incomplete?: boolean }
export type ChangeFile = { path: string; status: string }
export type Changes = { files: ChangeFile[]; diff: string; truncated: boolean; can_undo: boolean }
export type Shot = { src: string; caption: string }  // src: live data-URL or a persisted /screenshots URL

type VerifyState = {
  report: VerifyReport | null            // latest verification report for the active session
  escalations: Escalation[]              // pending overrule requests
  changes: Changes | null                // latest change summary (diff review card)
  screenshots: Shot[]                    // browser screenshots taken during the run
  undoing: boolean
  undone: boolean
  setReport: (r: VerifyReport) => void
  addScreenshot: (b64: string, caption: string) => void
  // Whose data this is. Without it the conversation's mount effect cleared a gallery the
  // session's own read had just filled, because the session id had not changed.
  session: string | null
  setScreenshots: (sessionId: string, shots: Shot[]) => void
  enterSession: (sessionId: string) => void
  addEscalation: (e: Escalation) => void
  resolveEscalation: (id: string, decision: EscalationDecision) => Promise<void>
  setChanges: (c: Changes) => void
  undo: (sessionId: string) => Promise<{ ok: boolean; error?: string }>
  clear: () => void
}

export const useVerify = create<VerifyState>((set) => ({
  report: null,
  escalations: [],
  changes: null,
  screenshots: [],
  session: null,
  undoing: false,
  undone: false,
  setReport: (report) => set({ report }),
  addScreenshot: (b64, caption) =>
    set((st) => ({ screenshots: [...st.screenshots, { src: `data:image/png;base64,${b64}`, caption }].slice(-12) })),
  setScreenshots: (sessionId, shots) => set({ screenshots: shots, session: sessionId }),
  // Called when the conversation shows a session — on a real switch, and on every mount.
  // Only a real switch throws anything away.
  enterSession: (sessionId) =>
    set((st) => (st.session === sessionId ? st : {
      report: null, escalations: [], changes: null, screenshots: [],
      undoing: false, undone: false, session: sessionId,
    })),
  addEscalation: (e) => set((s) => ({ escalations: [...s.escalations, e] })),
  resolveEscalation: async (id, decision) => {
    set((s) => ({ escalations: s.escalations.filter((e) => e.id !== id) }))
    await api.resolveEscalation(id, decision)  // "override" | "retry" (+5 attempts) | "stop"
  },
  setChanges: (changes) => set({ changes, undone: false }),
  undo: async (sessionId) => {
    set({ undoing: true })
    const res = await api.undoSession(sessionId)
    set(res.ok ? { undoing: false, undone: true, changes: null } : { undoing: false })
    return res
  },
  clear: () => set({ report: null, escalations: [], changes: null, screenshots: [], undoing: false, undone: false }),
}))
