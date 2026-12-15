import { describe, it, expect } from 'vitest'
import { planProgress, projectPhase, looksLarge, failedMilestones, blockedFooter, blockedGuide } from './planProgress'
import type { BlueprintNode } from './blueprintTree'

const n = (id: string, status: string, children: string[] = []): BlueprintNode =>
  ({ id, title: id, status, acceptance: '', interfaces: '', parent: null, children, delegation_id: null })

describe('planProgress', () => {
  it('counts tasks — the leaves — not the containers they sit in', () => {
    const nodes = [n('root', 'todo', ['a', 'b']), n('a', 'done'), n('b', 'todo')]
    expect(planProgress(nodes)).toEqual({ done: 1, total: 2 })
  })
  it('all tasks done → done === total', () => {
    const nodes = [n('root', 'done', ['a', 'b']), n('a', 'done'), n('b', 'done')]
    expect(planProgress(nodes)).toEqual({ done: 2, total: 2 })
  })
  it('the Global Front plan: one task left reads 12/13, not 13/15', () => {
    // A milestone over ten tasks, one of which (the menu shell) was split into four.
    const leaves = ['01', '02', '03', '04', '05', '06', '07', '08', 'm-a', 'm-b', 'm-c', 'm-d']
    const nodes = [
      n('milestone', 'todo', ['01', '02', '03', '04', '05', '06', '07', '08', '09-menu', '10-boot']),
      n('09-menu', 'done', ['m-a', 'm-b', 'm-c', 'm-d']),
      ...leaves.map((id) => n(id, 'done')),
      n('10-boot', 'in_progress'),
    ]
    expect(planProgress(nodes)).toEqual({ done: 12, total: 13 })
  })
  it('flat tree (leaves only) still works', () => {
    const nodes = [n('a', 'done'), n('b', 'todo')]
    expect(planProgress(nodes)).toEqual({ done: 1, total: 2 })
  })
})

const N = (id: string, status: string) => ({ id, title: id, status, children: [] } as any)

describe('projectPhase', () => {
  it('no scope + no tree → no_project', () => {
    expect(projectPhase({ scopeComplete: false, scopeStarted: false, nodes: [], running: false, blocked: false })).toBe('no_project')
  })
  it('scope started, not complete → scoping', () => {
    expect(projectPhase({ scopeComplete: false, scopeStarted: true, nodes: [], running: false, blocked: false })).toBe('scoping')
  })
  it('scope complete + no tree → scope_done', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [], running: false, blocked: false })).toBe('scope_done')
  })
  it('tree with todo, not running → plan_ready', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [N('a', 'todo')], running: false, blocked: false })).toBe('plan_ready')
  })
  it('running wins', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [N('a', 'in_progress')], running: true, blocked: false })).toBe('running')
  })
  it('blocked wins over plan_ready', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [N('a', 'blocked')], running: false, blocked: true })).toBe('blocked')
  })
  it('all nodes done → done', () => {
    // Plan is complete only when every node (leaf AND parent) is done.
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [N('a', 'done')], running: false, blocked: false })).toBe('done')
  })
  it('all nodes done including parent → done', () => {
    const nodes = [
      { id: 'root', title: 'root', status: 'done', children: ['a', 'b'] } as any,
      { id: 'a', title: 'a', status: 'done', children: [] } as any,
      { id: 'b', title: 'b', status: 'done', children: [] } as any,
    ]
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes, running: false, blocked: false })).toBe('done')
  })
  it('session run-status done but parent nodes todo → plan_ready (NOT done)', () => {
    // The core defect: session status "done" (run finished) but parent nodes still 'todo'.
    // running=false (session done), yet nodes remain. Must be plan_ready, never done.
    const nodes = [
      { id: 'root', title: 'root', status: 'todo', children: ['a', 'b'] } as any,
      { id: 'a', title: 'a', status: 'done', children: [] } as any,
      { id: 'b', title: 'b', status: 'done', children: [] } as any,
    ]
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes, running: false, blocked: false })).toBe('plan_ready')
  })
  it('stale in_progress leaf + session not running → plan_ready (A3 recoverable)', () => {
    // After a crash: session status is done/error, queue is empty, but a leaf is stuck in_progress.
    // running=false (derived from sessionStatus only) so phase must be plan_ready, not running.
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [N('a', 'in_progress'), N('b', 'todo')], running: false, blocked: false })).toBe('plan_ready')
  })
})

describe('looksLarge', () => {
  it('flags a long leaf', () => {
    expect(looksLarge({ body: 'x'.repeat(420), acceptance: '', children: [] })).toBe(true)
  })
  it('flags a multi-criteria leaf', () => {
    expect(looksLarge({ body: '', acceptance: 'A. B. C. D.', children: [] })).toBe(true)
  })
  it('does not flag a small leaf', () => {
    expect(looksLarge({ body: 'lille', acceptance: 'ét krav', children: [] })).toBe(false)
  })
  it('never flags a non-leaf', () => {
    expect(looksLarge({ body: 'x'.repeat(999), acceptance: '', children: ['a'] })).toBe(false)
  })
})

describe('projectPhase — the components stage', () => {
  it('sits between scope_done and the tree', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [], running: false, blocked: false, componentsComplete: false })).toBe('components')
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [], running: false, blocked: false, componentsComplete: true })).toBe('scope_done')
  })
  it('callers without component information keep the old behaviour', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [], running: false, blocked: false })).toBe('scope_done')
  })
  it('never interrupts an existing tree', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: [N('a', 'todo')], running: false, blocked: false, componentsComplete: false })).toBe('plan_ready')
  })
})


describe('a milestone that does not hold', () => {
  // Every task under m5-00 was done and green, and "the terrain rises" was never true. The status
  // cannot say so — a container whose children are done is rolled back to done — so its own record
  // has to.
  const tree = (passed: boolean) => [
    { ...n('m5-00', 'done'), children: ['m5-01'],
      check_results: [{ name: 'milestone verdict', type: 'verdict', container: true, passed, output: '' }] },
    { ...n('m5-01', 'done'), parent: 'm5-00' },
  ] as any

  it('is not a finished plan', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: tree(false), running: false, blocked: false })).toBe('blocked')
  })

  it('once it holds, the plan is done', () => {
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: tree(true), running: false, blocked: false })).toBe('done')
  })

  it("a verdict left over from before a leaf was split is not the milestone's own", () => {
    const t = tree(false)
    t[0].check_results[0].container = undefined
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes: t, running: false, blocked: false })).toBe('done')
  })
})

describe('what the blocked footer says', () => {
  const milestone = (status: string, passed: boolean | null, extra: object = {}) => ({
    ...n('m1', status), title: 'Milestone 1', children: ['a'],
    check_results: passed === null ? [] : [{ name: 'milestone verdict', type: 'verdict', container: true, passed, output: '' }],
    ...extra,
  }) as any

  it('says every task is done only when every task is done and nothing waits on a decision', () => {
    const nodes = [milestone('done', false), { ...n('a', 'done'), parent: 'm1' }]
    expect(blockedFooter(nodes, 0)).toBe("Every task is done, but 'Milestone 1' does not hold")
  })

  it('keeps the waiting decision when a task elsewhere is blocked', () => {
    // A milestone handed over at its cap, and a blocked task with its card still open.
    const nodes = [milestone('done', false), { ...n('a', 'done'), parent: 'm1' }, n('b', 'blocked')]
    const text = blockedFooter(nodes, 1)
    expect(text).toContain('Waiting for your decision')
    expect(text).not.toContain('Every task is done')
    expect(text).toContain("'Milestone 1' does not hold")
  })

  it('a milestone in a fix round is not a failed milestone', () => {
    // todo again, with its NO still on record and its fix task waiting, while the round runs — the
    // shape the engine writes (a done child alone would be rolled back to done by reconcile_done)
    const nodes = [{ ...milestone('todo', false), children: ['a', 'm1-fix-1'], fix_rounds: 1 },
      { ...n('a', 'done'), parent: 'm1' }, { ...n('m1-fix-1', 'todo'), parent: 'm1', fix_for: 'm1' }]
    expect(failedMilestones(nodes)).toEqual([])
  })

  it('a NO whose re-judge said nothing is shown as not judged, not as both', () => {
    const nodes = [milestone('done', false, { unjudged: 'its judge gave no verdict, twice', fix_rounds: 1 }),
      { ...n('a', 'done'), parent: 'm1' }]
    expect(blockedFooter(nodes, 0)).toBe("'Milestone 1' has not been judged yet")
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes, running: false, blocked: false })).toBe('blocked')
  })

  it('names a milestone nobody could judge, and does not call the plan done', () => {
    const nodes = [milestone('done', null, { unjudged: 'its judge gave no verdict, twice' }),
      { ...n('a', 'done'), parent: 'm1' }]
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes, running: false, blocked: false })).toBe('blocked')
    expect(blockedFooter(nodes, 0)).toBe("'Milestone 1' has not been judged yet")
  })

  it('a finished plan from before milestones were judged still reads done', () => {
    const nodes = [{ ...milestone('done', null), acceptance: 'The terrain rises.' }, { ...n('a', 'done'), parent: 'm1' }]
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes, running: false, blocked: false })).toBe('done')
  })
})

describe('a milestone handed over because its fix task got stuck', () => {
  // todo (its fix task is under it), the fix task blocked with no card, a NO on record
  const nodes = [
    { ...n('m1', 'todo', ['a', 'm1-fix-1']), title: 'Milestone 1', fix_rounds: 2,
      check_results: [{ name: 'sh gate.sh', type: 'command', container: true, passed: false, output: '' }] },
    { ...n('a', 'done'), parent: 'm1' },
    { ...n('m1-fix-1', 'blocked'), parent: 'm1', fix_for: 'm1' },
  ] as any

  it('reads as not holding, not as a plan ready to run', () => {
    expect(failedMilestones(nodes).map((x: any) => x.id)).toEqual(['m1'])
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes, running: false, blocked: false })).toBe('blocked')
    expect(blockedFooter(nodes, 0)).toBe("'Milestone 1' does not hold")
  })

  it('a fix round simply waiting for its turn is not a failure', () => {
    const waiting = nodes.map((x: any) => (x.id === 'm1-fix-1' ? { ...x, status: 'todo' } : x))
    expect(failedMilestones(waiting)).toEqual([])
  })
})

describe('a plan that finished without its deliverable', () => {
  const nodes = [n('a', 'done')]
  const plan = { census: { ok: false, reason: 'nothing', missing: ['src/terrain.js'],
    promised_by: { 'src/terrain.js': ['Terrain channel'] } } }

  it('names the task that promised what is missing, and says what moves it', () => {
    expect(blockedFooter(nodes, 0, plan)).toBe(
      "The plan finished without its deliverable — missing src/terrain.js (promised by 'Terrain channel')")
    expect(blockedGuide(nodes, 0, plan)).toContain('reset the task that promised it')
  })

  it('a decision waiting still comes first in the guide', () => {
    expect(blockedGuide(nodes, 1, plan)).toContain('waiting for your decision')
  })
})


describe('a cancelled task', () => {
  it('is not counted as work still to do', () => {
    const nodes = [n('a', 'done'), n('b', 'cancelled'), n('c', 'todo')]
    expect(planProgress(nodes)).toEqual({ done: 1, total: 2 })
  })
  it('a plan whose tasks are all done or cancelled is done', () => {
    const nodes = [n('root', 'done', ['a', 'b']), n('a', 'done'), n('b', 'cancelled')]
    expect(projectPhase({ scopeComplete: true, scopeStarted: true, nodes, running: false, blocked: false })).toBe('done')
  })
  it('a failed deliverable census still reads on a plan finished with a cancelled task', () => {
    const nodes = [n('a', 'done'), n('b', 'cancelled')]
    const plan = { census: { ok: false, reason: 'nothing', missing: ['src/x.js'], promised_by: {} } }
    expect(blockedFooter(nodes, 0, plan)).toContain('The plan finished without its deliverable')
  })
})
