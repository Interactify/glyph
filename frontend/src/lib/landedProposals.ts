// A proposal that has LANDED — merged into your branch, or an initiative you accepted — is finished
// work. It stayed on the board next to everything still to do, so a repo whose audit had been worked
// through read as sixteen open items when only one was left. Split them off, keep the count, and let
// the board offer them back rather than throwing the history away.
export type Landed = { status: string; source?: Record<string, unknown> }

// `pr_open` is deliberately NOT here: a PR still needs merging, so it is outstanding work.
const LANDED = new Set(['merged', 'accepted'])

// A finding whose plan ran to the end (backend improve/dispatch.py settle_planned_findings) is
// `delivered` with `plan_done`. Unlike a delivered fix there is no branch left to merge — the plan
// did the work — so it is finished work too.
export function isLanded(p: Landed): boolean {
  return LANDED.has(p.status) || (p.status === 'delivered' && p.source?.plan_done === true)
}

// An item set aside — "not now", by the person or by the cap on what waits for them
// (backend improve/attention.py) — is not landed (nothing was done with it) and not waiting for a
// decision either. It goes behind the same toggle, counted separately, so the board shows only
// what is still asked of the person.
// `planned` is deliberately NOT here: a finding handed to a plan is not open either (the backend
// neither counts it against the cap nor lets autopilot pick it), but its card is the way to the plan,
// so it stays on the board like a fix in progress.
const SET_ASIDE = new Set(['deferred'])

export function isSetAside(p: Landed): boolean {
  return SET_ASIDE.has(p.status)
}

export function splitLanded<T extends Landed>(proposals: T[], showLanded = false): {
  visible: T[]; landed: T[]; landedCount: number; deferredCount: number; allLanded: boolean
} {
  const landed = proposals.filter(isLanded)
  const deferred = proposals.filter(isSetAside)
  const open = proposals.filter((p) => !isLanded(p) && !isSetAside(p))
  return {
    visible: showLanded ? proposals : open,
    landed,
    landedCount: landed.length,
    deferredCount: deferred.length,
    // Everything done AND there was something to do — the board says so instead of rendering nothing.
    // Not when something was only set aside: that was not done, and must not read as if it were.
    allLanded: open.length === 0 && landed.length > 0 && deferred.length === 0,
  }
}
