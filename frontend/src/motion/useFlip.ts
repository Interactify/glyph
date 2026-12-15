import { useRef } from 'react'

/**
 * Whether a row has been SEEN running and has since settled — the one moment its status may move.
 *
 * g-done (the ✓ pop) and g-fail (the border flash) mark a status that just flipped. Put on every
 * finished row they would replay for the whole history each time a session opens — hundreds of rows
 * popping at once for nothing that happened now. So the class is added only by a row that was
 * mounted running and then changed: otherwise every class on a row is static.
 */
export function useFlipped(status: string | undefined): boolean {
  const seenRunning = useRef(status === 'running')
  if (status === 'running') seenRunning.current = true
  return seenRunning.current && status !== 'running'
}
