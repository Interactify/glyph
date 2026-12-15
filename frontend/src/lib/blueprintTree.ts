export type CheckResult = {
  name: string
  /** null = skipped, or could not run (see `broken`) — counted neither for nor against the task */
  passed: boolean | null
  output: string
  /** Why the check itself could not run (the planner's command is wrong, not the work) */
  broken?: string
  /** Check type from the verify work — determines structural vs functional severity */
  type?: 'file_exists' | 'file_contains' | 'command' | 'http_ok' | string
  /** What the check ran or looked at — the command, the file, or the address */
  command?: string
  path?: string
  url?: string
  /** Set when this task wrote the check itself. A pass of it never counts as independent proof. */
  self_authored?: string
  /** Set when the check ran where this task changed nothing (another repository, or a suite of a
   *  repository it did not touch) — why a pass of it is no proof of this task's work. */
  not_the_work?: string
  /** A check Glyph read out of the acceptance and did not run, because nothing said where it
   *  belongs (`broken` says why). Not a failure of the check, unlike a plain `broken`. */
  unjudged?: boolean
  /** A milestone's OWN record — its declared checks and its verdict — as opposed to the leaf
   *  results a node carries from before it was split */
  container?: boolean
}

/** What is on record about the plan as a whole — a deliverable census that failed. */
export type PlanRecord = {
  census?: { ok: boolean; reason: string; missing?: string[]; promised_by?: Record<string, string[]> }
}

export type BlueprintNode = {
  id: string; title: string; status: string
  acceptance: string; interfaces: string; parent: string | null; children: string[]
  delegation_id?: string | null
  check_results?: CheckResult[]
  /** A milestone whose own promise has not been judged, and why ("" once it has been) */
  unjudged?: string
  /** How many rounds the engine has spent making this milestone hold */
  fix_rounds?: number
  /** On a task the engine added to make a milestone hold: that milestone's id */
  fix_for?: string
  /** Task ids this one waits for. [] = starts right away; null/undefined = not said */
  after?: string[] | null
  /** The task's completion report as one line (backend agent/report.py one_line) — "" when none */
  report_line?: string
  /** Why the task was cancelled ("" when it was not) */
  cancel_reason?: string
  /** "coordinator" on a task Glyph added while the plan ran */
  added_by?: string
}

/** What a task waits for, as the plan view shows it: nothing when the planner did not say. */
export function afterLabel(node: BlueprintNode): string {
  if (node.after == null) return ''
  if (node.after.length === 0) return 'starts right away'
  return `after ${node.after.join(', ')}`
}

export function flattenTree(nodes: BlueprintNode[]): { node: BlueprintNode; depth: number }[] {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const rows: { node: BlueprintNode; depth: number }[] = []
  const seen = new Set<string>()
  const walk = (n: BlueprintNode, depth: number) => {
    if (seen.has(n.id)) return
    seen.add(n.id)
    rows.push({ node: n, depth })
    for (const cid of n.children) {
      const c = byId.get(cid)
      if (c) walk(c, depth + 1)
    }
  }
  for (const n of nodes) if (!n.parent) walk(n, 0)
  // Append orphans (parent pointer references a missing node) at depth 0
  for (const n of nodes) if (!seen.has(n.id)) walk(n, 0)
  return rows
}
