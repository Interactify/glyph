import { useSessionState } from '../store/sessionState'
import { Pill } from './ui'

/** `+N at once` beside the current task's title when other tasks of the plan run beside it (a wave,
 *  parallel C3), their titles as its tooltip. Nothing at all for a task that runs alone. */
export function RunningAtOnce({ sessionId }: { sessionId: string }) {
  const running = useSessionState((s) => s.get(sessionId).currentActivity?.running)
  if (!running || running.length === 0) return null
  return (
    <Pill active title={running.join(', ')}>
      +{running.length} at once
    </Pill>
  )
}
