/**
 * A `delegate` call and the sub-agent it started are one thing, shown as one line.
 *
 * The call arrives first, as a tool row ("delegate · <task>"); a moment later the sub-agent opens
 * its own row with the same task, its playbook, its status and its thread behind a click. Shown
 * both, three delegations read as six lines — three "delegate" and then three "review" — as if the
 * reviews were something else that happened after. The sub-agent's row says everything the call's
 * row did and more, so the call's row goes.
 *
 * Matched on the call id the sub-agent carries (DelegationStarted.call_id), never on position or on
 * the task text. A call no sub-agent answers — refused, malformed, still on its way — keeps its row,
 * since nothing else would show it.
 */
import type { Message } from '../store/sessionState'

export function withoutStartedDelegateCalls(messages: Message[]): Message[] {
  let started: Set<string> | null = null
  for (const m of messages) {
    if (m.role === 'subagent' && m.callId) (started ??= new Set()).add(m.callId)
  }
  if (!started) return messages
  const answered = started
  return messages.filter((m) => !(m.role === 'tool' && m.tool === 'delegate' && m.refId && answered.has(m.refId)))
}
