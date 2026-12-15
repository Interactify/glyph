import type { BlueprintNode, PlanRecord } from './blueprintTree'

/**
 * Tasks done / tasks in the plan — the leaves, which are the work.
 *
 * It used to count every node, containers included. A container is not a task: it is done when its
 * children are, so it moved the counter a second time for work already counted, and never for work of
 * its own. The Global Front plan read "13/15" with one task left — thirteen tasks, twelve done, plus a
 * milestone and a menu shell that had been split into four.
 *
 * A cancelled task is no work: it is in neither count.
 *
 * Completeness is a separate question and still asks every node (projectPhase, is_complete on the
 * backend): a parent the rollup has not reached yet means the plan is not done.
 */
export function planProgress(nodes: BlueprintNode[]): { done: number; total: number } {
  const tasks = nodes.filter((n) => n.children.length === 0 && n.status !== 'cancelled')
  return { done: tasks.filter((n) => n.status === 'done').length, total: tasks.length }
}

/**
 * The milestones whose own promise did not hold — every task under them done, and still not true.
 *
 * Read off the container's own record (results the backend marks `container`), not off the status:
 * a container whose children are all done is rolled back to done by `reconcile_done`, so the status
 * alone would say "Done ✓" over a milestone the verifier just rejected.
 */
export function failedMilestones(nodes: BlueprintNode[]): BlueprintNode[] {
  // A NO under a "not judged" mark predates the latest work — its fix ran, and its judge said
  // nothing since. Saying both "does not hold" and "has not been judged yet" about one milestone
  // contradicts itself; the newer fact is the one shown.
  // Done, or handed over because the task that was to make it hold got stuck: that milestone is todo
  // (its fix task is under it), and without this the tab read "ready to run" over a milestone the
  // inbox said needs you.
  const stuck = new Set(nodes.filter((n) => n.fix_for && n.status === 'blocked').map((n) => n.fix_for))
  return nodes.filter((n) => n.children.length > 0 && (n.status === 'done' || stuck.has(n.id)) && !n.unjudged
    && (n.check_results ?? []).some((r) => r.container && r.passed === false))
}

/**
 * The finished milestones nobody has judged yet — their judge gave no verdict, or the run was stopped
 * or paused before it got to them. Not a no; not done either. Read off the marker the backend writes
 * (`unjudged`), not guessed from a missing verdict: a plan finished before milestones were judged at
 * all has none, and would otherwise never read done again.
 */
export function unjudgedMilestones(nodes: BlueprintNode[]): BlueprintNode[] {
  return nodes.filter((n) => n.children.length > 0 && n.status === 'done' && !!n.unjudged)
}

/**
 * What the blocked footer says. "Every task is done" only when every task IS done and nothing waits on
 * a decision: a milestone given up at its cap used to replace "Waiting for your decision" with that
 * sentence while a task elsewhere sat blocked with its card open.
 */
export function blockedFooter(nodes: BlueprintNode[], decisionsWaiting: number, plan: PlanRecord = {}): string {
  const names = (ns: BlueprintNode[]) => ns.map((n) => `'${n.title}'`).join(', ')
  const failed = failedMilestones(nodes)
  const notJudged = unjudgedMilestones(nodes)
  const allDone = nodes.length > 0 && nodes.every((n) => n.status === 'done' || n.status === 'cancelled')
  const every = nodes.some((n) => n.status === 'cancelled') ? 'Every task is finished' : 'Every task is done'
  const parts: string[] = []
  if (decisionsWaiting > 0) parts.push('Waiting for your decision')
  if (failed.length > 0) {
    parts.push(allDone && decisionsWaiting === 0
      ? `${every}, but ${names(failed)} does not hold`
      : `${names(failed)} does not hold`)
  }
  if (notJudged.length > 0) parts.push(`${names(notJudged)} has not been judged yet`)
  if (allDone && plan.census && plan.census.ok === false) {
    const by = plan.census.promised_by ?? {}
    const missing = (plan.census.missing ?? []).slice(0, 4).map((m) =>
      (by[m] ?? []).length ? `${m} (promised by ${(by[m] ?? []).map((t) => `'${t}'`).join(', ')})` : m)
    parts.push(`The plan finished without its deliverable${missing.length ? ` — missing ${missing.join(', ')}` : ''}`)
  }
  return parts.join(' — ') || 'Waiting for your decision'
}

export function looksLarge(node: { body?: string; acceptance?: string; children: unknown[] }): boolean {
  if (node.children.length > 0) return false
  const body = node.body ?? '', acc = node.acceptance ?? ''
  if (body.length + acc.length > 400) return true
  const criteria = acc.split(/\. |\s·\s|\sog\s|\+/).map((s) => s.trim()).filter(Boolean)
  return criteria.length >= 3
}

export type ProjectPhase = 'no_project' | 'scoping' | 'components' | 'scope_done' | 'plan_ready' | 'running' | 'blocked' | 'done'

export function projectPhase(a: {
  scopeComplete: boolean; scopeStarted: boolean; nodes: BlueprintNode[]; running: boolean; blocked: boolean
  // what is on record about the plan as a whole (a failed deliverable census)
  plan?: PlanRecord
  // undefined = the caller has no component information (older call sites) → the phase is skipped,
  // which preserves the old behaviour exactly
  componentsComplete?: boolean
}): ProjectPhase {
  if (a.running) return 'running'
  if (a.blocked || failedMilestones(a.nodes).length > 0) return 'blocked'
  if (a.nodes.length > 0) {
    // Plan is complete only when EVERY node (leaf AND parent) is done.
    // Checking all nodes (not just leaves) prevents the session run-status from masquerading as
    // plan-complete while parent phases are still 'todo'. After backend parent-rollup (Task 1),
    // parents flip to 'done' when all their children are done, so this is accurate.
    if (a.nodes.every((n) => n.status === 'done' || n.status === 'cancelled')) {
      // Every task done and a milestone that does not hold, or that nobody has judged, is not a
      // finished plan — and the blocked footer is where Run plan is, to judge or fix it again.
      return failedMilestones(a.nodes).length > 0 || unjudgedMilestones(a.nodes).length > 0
        || a.plan?.census?.ok === false
        ? 'blocked' : 'done'
    }
    return 'plan_ready'
  }
  // no tree yet. The backend resolves the same phase from disk (plan_phases.plan_phase) — this
  // mirror only drives which button shows.
  if (a.scopeComplete && a.componentsComplete === false) return 'components'
  if (a.scopeComplete) return 'scope_done'
  if (a.scopeStarted) return 'scoping'
  return 'no_project'
}

/** The guide line under a blocked plan — what will actually move it. */
export function blockedGuide(nodes: BlueprintNode[], decisionsWaiting: number, plan: PlanRecord = {}): string {
  if (decisionsWaiting > 0) return 'Step 4 of 4 — waiting for your decision to continue'
  const onlyCensus = plan.census?.ok === false && failedMilestones(nodes).length === 0
    && unjudgedMilestones(nodes).length === 0
  // Running the plan again changes nothing a finished tree has done: the task that promised the
  // missing file is what has to go back in line.
  if (onlyCensus) return 'Step 4 of 4 — reset the task that promised it, then run the plan again'
  return 'Step 4 of 4 — the plan is not settled; Run plan judges and fixes what is left'
}
