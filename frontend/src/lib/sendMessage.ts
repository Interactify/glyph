import { api } from './api'
import { useSessionState } from '../store/sessionState'

/**
 * Send a message and say what became of it.
 *
 * The server decides: a message typed while a run is working goes to that run — a plan's coordinator
 * answers it as soon as a model slot is free, an ordinary run takes it at its next step; anything
 * else becomes the next task. That answer comes back as `answered_during_run`,
 * and it was thrown away — so writing to a running agent looked identical to writing to an idle
 * one, with no way to tell whether you had asked a question or added work.
 */
export async function sendInto(
  sessionId: string,
  text: string,
  opts: { effort?: string; deepResearch?: boolean; depth?: string; verify?: boolean
          forceSkill?: string; attachments?: string[] } = {},
): Promise<void> {
  const res = await api.enqueueTask(
    sessionId, text, opts.effort ?? '', opts.deepResearch ?? false, opts.depth ?? 'grundig',
    opts.verify ?? true, opts.forceSkill, opts.attachments,
  )
  const note = useSessionState.getState().addNote
  if (res?.answered_during_run === true) {
    note(sessionId, 'Sent to the running conversation — it will be answered while it works.')
  } else if (res?.answered_during_run === false) {
    note(sessionId, 'Queued as the next task.')
  }
  // Neither: an older server, or an idle session that said nothing about it. Say nothing.
}
