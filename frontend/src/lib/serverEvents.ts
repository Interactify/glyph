import type { ServerEvent } from './events'
import { createFrameBatcher, type FrameBatcher } from './frameBatch'
import { useSessionState } from '../store/sessionState'
import { useQueue } from '../store/queue'
import { useLlmQueue } from '../store/llmQueue'
import { useLivingPlan } from '../store/livingPlan'
import { useSessions } from '../store/sessions'
import { useKnowledge } from '../store/knowledge'
import { useProcesses } from '../store/processes'
import { useApprovals, pendingFromEvent } from '../store/approvals'
import { usePasswords } from '../store/passwords'
import { useClarify } from '../store/clarify'
import { useBlocked } from '../store/blocked'
import { useConflicts } from '../store/conflicts'
import { useVerify } from '../store/verify'
import { useGlobalStats } from '../store/globalStats'
import { useDelegations } from '../store/delegations'
import { useInbox } from '../store/inbox'
import { useToasts } from '../store/toasts'
import { useOverview } from '../store/overview'
import { useBlueprint } from '../store/blueprint'
import { useScope } from '../store/scope'
import { useOpenChats } from '../store/openChats'
import { useWaiting } from '../store/needsYou'
import PROMPT_EVENTS from './promptEvents.generated.json'

// Where the WebSocket feeds the stores: every server event goes through here, from App's `connect`.
// It used to be App's own callback, one store update per message; it is a module now so the batcher
// the app runs is the one the tests drive (src/lib/serverEvents.test.ts, src/perf/renderCounts).

/**
 * The events that need the person, applied the moment they arrive rather than on the next frame:
 * the prompts (a question, an approval, a password, a blocked task, a rejected verification, a
 * branch that did not land) and a run that failed. Everything queued before one is applied with it,
 * in order.
 *
 * The prompts are the engine's own `_PROMPT_EVENT_TYPES`, read from a file a backend test writes and
 * holds equal to it (tests/backend/test_prompt_events_shared_with_frontend.py) — a hand-kept copy
 * would let a new prompt type silently wait for a frame (A3 final review M6). `session_needs_you` is
 * with them: it is how a session that is NOT on screen says it waits for you (C4).
 */
const ATTENTION = new Set<string>([...PROMPT_EVENTS, 'run_error', 'session_needs_you'])
export const needsAttention = (e: { type: string }): boolean => ATTENTION.has(e.type)

function playChime() {
  try {
    const ctx = new (window.AudioContext || (window as any).webkitAudioContext)()
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.connect(gain)
    gain.connect(ctx.destination)
    osc.type = 'sine'
    osc.frequency.setValueAtTime(880, ctx.currentTime)
    osc.frequency.setValueAtTime(1175, ctx.currentTime + 0.1)
    gain.gain.setValueAtTime(0.0001, ctx.currentTime)
    gain.gain.exponentialRampToValueAtTime(0.15, ctx.currentTime + 0.02)
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.35)
    osc.start()
    osc.stop(ctx.currentTime + 0.36)
  } catch {
    /* ignore */
  }
}

function notifyDone(title: string) {
  if (document.hasFocus()) return
  playChime()
  try {
    if (Notification?.permission === 'granted') new Notification('Glyph', { body: `Done: ${title}` })
  } catch {
    /* ignore */
  }
}

/** What one event does outside the per-session state: the queue, the prompts, the sidebar's status,
 *  the toasts and the chime. None of it reads the per-session state, and that state reads none of it,
 *  so applying a frame's events there first and then these in order is the same as interleaving. */
function sideEffects(e: ServerEvent): void {
  if (e.type === 'queue_state') useQueue.getState().setState(e.paused, e.items, (e as any).pause_after_task)
  if (e.type === 'llm_queue') useLlmQueue.getState().setCalls(e.calls ?? [], e.speed)
  if (e.type === 'plan_updated') useLivingPlan.getState().setPlan(e.session_id, e.plan ?? null)
  if (e.type === 'session_flags' && typeof e.plan_mode === 'boolean') {
    useSessions.getState().setFlags(e.session_id, { plan_mode: e.plan_mode ? 1 : 0 })
  }
  if (e.type === 'session_renamed') useSessions.getState().setTitle(e.session_id, e.title)
  if (e.type === 'open_chat_added') useOpenChats.getState().add(e.chat)
  if (e.type === 'open_chat_removed') useOpenChats.getState().remove(e.session_id)
  if (e.type === 'session_renamed') useOpenChats.getState().patch(e.session_id, { title: e.title })
  if (e.type === 'session_needs_you') useOpenChats.getState().patch(e.session_id, { needs_you: e.count })
  if (e.type === 'session_needs_you') useWaiting.getState().set(e.session_id, e.project_id, e.count)
  if (e.type === 'knowledge_learned') useKnowledge.getState().refresh()
  if (e.type === 'process') useProcesses.getState().applyEvent((e as any).process)
  if ((e.type === 'approval_requested' || e.type === 'app_access_requested')
      && e.session_id === useSessions.getState().selectedId) {
    const card = pendingFromEvent(e as any)
    if (card) useApprovals.getState().add(card)
  }
  if (e.type === 'prompt_withdrawn') {
    // Whoever asked has gone. Cleared for any session: the id is unique, and a card left over
    // from a session you have since left must not come back when you return to it. A password
    // prompt, or an approval card whose command was ended while it waited (2026-10-02: three
    // `rm -rf` cards stayed up for commands that would never run).
    usePasswords.getState().remove(e.id)
    useApprovals.getState().remove(e.id)
  }
  if (e.type === 'password_requested' && e.session_id === useSessions.getState().selectedId) {
    usePasswords.getState().add({ id: e.id, prompt: e.prompt })
  }
  if (e.type === 'clarify_requested' && e.session_id === useSessions.getState().selectedId) {
    useClarify.getState().add({ id: e.id, question: e.question, options: e.options ?? [], multi: e.multi ?? false, area: e.area, intro: e.intro, can_skip: e.can_skip, questions: e.questions })
  }
  // A writing sub-agent's branch that did not land (feat/parallel): its card, and its withdrawal
  // once answered. Withdrawn for any session, like a withdrawn password: the id is unique.
  if (e.type === 'branch_conflict' && e.session_id === useSessions.getState().selectedId) {
    useConflicts.getState().add({ id: e.id, session_id: e.session_id, delegation_id: e.delegation_id, task: e.task ?? '', branch: e.branch, files: e.files ?? [],
                                  ...(e.kind ? { kind: e.kind } : {}), ...(e.reason ? { reason: e.reason } : {}),
                                  ...(e.onto ? { onto: e.onto } : {}),
                                  ...(e.commands?.length ? { commands: e.commands } : {}) })
  }
  if (e.type === 'branch_conflict_resolved') {
    useConflicts.getState().withdraw(e.id)
  }
  if (e.type === 'blocked_task_resolved') {
    useBlocked.getState().withdraw(e.id)
  }
  if (e.type === 'blocked_task' && e.session_id === useSessions.getState().selectedId) {
    useBlocked.getState().add({ id: e.id, task_id: e.task_id, title: e.title ?? '', feedback: e.feedback ?? '', session_id: e.session_id })
  }
  // When a top-level run ends, read the cards back from the server instead of assuming. They are
  // not awaited by the run any more, so a chat run ending said nothing about them — and clearing
  // them took every still-blocked task's question off the screen until a refresh. Sub-agent
  // run_finished events carry a delegation_id and mean nothing here.
  if (e.type === 'run_finished' && !(e as any).delegation_id && (e as any).session_id === useSessions.getState().selectedId) {
    const sid = (e as any).session_id
    useBlocked.getState().sync(sid, () => useSessions.getState().selectedId === sid)
  }
  if (e.type === 'verification_report' && e.session_id === useSessions.getState().selectedId) {
    useVerify.getState().setReport({ ok: e.ok, report: e.report, incomplete: e.incomplete })
  }
  if (e.type === 'verify_escalation' && e.session_id === useSessions.getState().selectedId) {
    useVerify.getState().addEscalation({ id: e.id, feedback: e.feedback, incomplete: e.incomplete })
  }
  if (e.type === 'change_summary' && e.session_id === useSessions.getState().selectedId) {
    useVerify.getState().setChanges({ files: e.files, diff: e.diff, truncated: e.truncated, can_undo: e.can_undo })
  }
  if (e.type === 'screenshot' && e.session_id === useSessions.getState().selectedId) {
    useVerify.getState().addScreenshot(e.b64, e.caption)
  }
  if (e.type === 'token_usage') {
    useGlobalStats.getState().add(e.prompt, e.completion)  // live, all sessions
  }
  if (e.type === 'global_saved') {
    useGlobalStats.getState().set(e.tokens_in, e.tokens_out)  // authoritative total at task end
  }
  if ((e.type === 'delegation_started' || e.type === 'delegation_complete') &&
      e.session_id && e.session_id === useSessions.getState().selectedId) {
    useDelegations.getState().load(e.session_id)
  }
  if (e.type === 'notification') {
    useInbox.getState().addLive(e as any)
    if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      try { new Notification(e.title, { body: e.body }) } catch { /* ignore */ }
    }
    // Stuck is as loud as done: a blocked plan, an unanswered question, or a verification
    // that needs the user's call chimes exactly like a finished run does — the asymmetry
    // where "done" rang and "I need you" was silent was exactly backwards for an employee.
    if ((e.kind === 'escalation' || e.kind === 'error') && !document.hasFocus()) {
      playChime()
    }
  }
  if (e.type === 'session_status') {
    useSessions.getState().setStatus(e.session_id, e.status)
    useOpenChats.getState().patch(e.session_id, { status: e.status })
    const s = useSessions.getState().sessions.find((x) => x.id === e.session_id)
    if (e.status === 'done' && e.session_id !== useSessions.getState().selectedId) {
      useToasts.getState().push(`Done: ${s?.title ?? 'session'}`, 'success')
    }
    if (e.status === 'done') notifyDone(s?.title ?? 'session')
  }
  if (e.type === 'session_status' || e.type === 'queue_state' || e.type === 'notification') {
    useOverview.getState().load()
  }
  if (e.type === 'blueprint_updated' && e.session_id === useSessions.getState().selectedId) {
    useBlueprint.getState().load(e.session_id)
  }
  // A run's end too: the requirements ledger changes inside a run and sends no event of its own.
  if ((e.type === 'scope_updated' || e.type === 'spec_updated' || e.type === 'session_status')
      && e.session_id === useSessions.getState().selectedId) {
    useScope.getState().load(e.session_id)
  }
}

/**
 * A frame's events, in order: the per-session state in ONE update (one notification, one render),
 * then each event's other effects. A throw in one event's effects is that event's alone — the
 * socket swallowed one per message (lib/ws.ts), and a frame must not lose the events after it.
 */
export function applyServerEvents(events: ServerEvent[]): void {
  // per-session state is updated for EVERY session, not just the active one
  useSessionState.getState().handleEvents(events as (ServerEvent & { session_id?: string })[])
  for (const e of events) {
    try {
      sideEffects(e)
    } catch (err) {
      console.error('server event not applied', e.type, err)
    }
  }
}

/** The socket's feed: one batch per animation frame, what needs the person at once. */
export function createServerEventBatcher(): FrameBatcher<ServerEvent> {
  return createFrameBatcher(applyServerEvents, needsAttention)
}
