import { useEffect, useMemo } from 'react'
import { create } from 'zustand'
import { useApprovals } from './approvals'
import { usePasswords } from './passwords'
import { useVerify } from './verify'
import { useConflicts } from './conflicts'

// The right-hand activity rail is hidden until asked for (redesign A2 Task 0, the person's own
// request: "skjult per default, så det er noget man kan trykke frem"). Hidden is only safe because
// of the other half: nothing that needs the person may hide in it. So a prompt the rail shows — an
// approval, a sudo password, a rejected verification, a branch that did not land (a conflict, or a
// landing interrupted part-way) — opens it by itself, ONCE per prompt id, and a
// person who closes it again is left alone until the next prompt arrives.
//
// Open/closed is remembered per viewer in localStorage. Only the PERSON's choice is remembered: the
// rail opening itself for a prompt is the app's decision, and writing it down would make a closed
// rail come back open on every later load because of one approval.

export const RAIL_CACHE_KEY = 'glyph-ui-rail'

/** The remembered choice; closed when nothing was chosen or storage is blocked. */
export function readRailOpen(): boolean {
  try {
    return localStorage.getItem(RAIL_CACHE_KEY) === 'open'
  } catch {
    return false
  }
}

/** md and up, where the rail is a column beside the conversation rather than a drawer over it. */
export const WIDE_QUERY = '(min-width: 768px)'

/** Whether the window is md or wider; false where it cannot be told (the rail then starts closed). */
export function isWide(): boolean {
  try {
    return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      && window.matchMedia(WIDE_QUERY).matches
  } catch {
    return false
  }
}

/**
 * Where the rail starts on load. The remembered choice applies from md up only: under md the rail is
 * a full-screen drawer with a backdrop, and "open" remembered on a desktop in the same browser profile
 * would land a phone with the conversation covered before it was touched (final review I5). A prompt
 * still opens it by itself on any width (`notice`).
 */
export function initialRailOpen(): boolean {
  return readRailOpen() && isWide()
}

function rememberRail(open: boolean): void {
  try {
    localStorage.setItem(RAIL_CACHE_KEY, open ? 'open' : 'closed')
  } catch {
    /* private mode / blocked storage — the choice lasts this page only */
  }
}

type RailState = {
  open: boolean
  /** Every prompt id the rail has already opened for — kept, so one that is withdrawn and comes
   *  back under the same id does not reopen a rail the person closed on it. */
  seen: string[]
  /** The person's choice: remembered. */
  setOpen: (open: boolean) => void
  toggle: () => void
  /** The prompts on screen now; opens the rail (not remembered) if any of them is new. */
  notice: (ids: string[]) => void
}

export const useRail = create<RailState>((set, get) => ({
  open: initialRailOpen(),
  seen: [],
  setOpen: (open) => { rememberRail(open); set({ open }) },
  toggle: () => get().setOpen(!get().open),
  notice: (ids) => {
    const seen = get().seen
    const fresh = ids.filter((id) => !seen.includes(id))
    if (!fresh.length) return
    set({ seen: [...seen, ...fresh], open: true })
  },
}))

/** What the rail renders as a prompt today (Actions.tsx `ActionsSection`): approvals, passwords,
 *  verification escalations and branch-conflict cards (which include the interrupted-landing card).
 *  Kind-prefixed: the four come from different askers and nothing makes their ids unique across one
 *  another. Blocked tasks are NOT here — they are answered in the plan
 *  (BlueprintPanel), not in the rail. */
export function useRailPrompts(): string[] {
  const approvals = useApprovals((s) => s.pending)
  const passwords = usePasswords((s) => s.pending)
  const escalations = useVerify((s) => s.escalations)
  const conflicts = useConflicts((s) => s.pending)
  return useMemo(() => [
    ...approvals.map((a) => `approval:${a.id}`),
    ...passwords.map((p) => `password:${p.id}`),
    ...escalations.map((e) => `escalation:${e.id}`),
    ...conflicts.map((c) => `conflict:${c.id}`),
  ], [approvals, passwords, escalations, conflicts])
}

/** Mounted once (App): opens the rail for every prompt it has not opened for yet. */
export function useRailAutoOpen(): void {
  const prompts = useRailPrompts()
  useEffect(() => { useRail.getState().notice(prompts) }, [prompts])
}
