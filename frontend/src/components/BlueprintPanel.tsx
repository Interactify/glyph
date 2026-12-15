import { useState, useEffect, useRef } from 'react'
import { useBlueprint } from '../store/blueprint'
import { useBlocked } from '../store/blocked'
import { useSessions } from '../store/sessions'
import { useScope } from '../store/scope'
import { useComponents } from '../store/components'
import { useProjects } from '../store/projects'
import { useQueue } from '../store/queue'
import type { PlanReviewResult } from '../lib/api'
import { flattenTree, afterLabel } from '../lib/blueprintTree'
import { planProgress, projectPhase, looksLarge, blockedFooter, blockedGuide } from '../lib/planProgress'
import { scopeProgress } from '../lib/scopeProgress'
import { api } from '../lib/api'
import { EmptyState } from './EmptyState'
import { Icon } from './Icon'
import { Button } from './ui/Button'
import { Card, Field, Input, SectionHeader } from './ui'
import { ScopeCard } from './ScopeCard'
import { SpecCard } from './SpecCard'
import { useToasts } from '../store/toasts'
import { PlanCockpit } from './PlanCockpit'
import { PlanBox } from './PlanBox'
import { planBoxState } from '../lib/status'
import type { IconName } from './Icon'
import { useSessionState, type Message } from '../store/sessionState'
import { ThreadLine, threadKey, useDelegationRows } from './ActionThread'
import type { BlueprintNode, CheckResult } from '../lib/blueprintTree'

type StatusKey = 'todo' | 'in_progress' | 'done' | 'blocked' | 'cancelled'

const STATUS_LABEL: Record<StatusKey, string> = {
  todo: 'To do',
  in_progress: 'In progress',
  done: 'Done',
  blocked: 'Blocked',
  cancelled: 'Cancelled',
}

// Map each status to a CSS class-free inline style using design tokens.
// We cannot use bg-[] with CSS vars in Tailwind JIT unless the var is static,
// so we use inline style for the dynamic token colours.
const STATUS_STYLE: Record<StatusKey, { bg: string; text: string }> = {
  todo:        { bg: 'var(--border-soft)', text: 'var(--faint)' },
  in_progress: { bg: 'var(--accent-soft)', text: 'var(--accent)' },
  done:        { bg: 'var(--success-bg)',  text: 'var(--success)' },
  blocked:     { bg: 'var(--danger-bg)',   text: 'var(--danger)' },
  cancelled:   { bg: 'var(--border-soft)', text: 'var(--faint)' },
}

const STATUS_ICON: Record<StatusKey, IconName> = {
  todo:        'dot',
  in_progress: 'hourglass',
  done:        'check',
  blocked:     'alert',
  cancelled:   'x',
}

function statusStyle(status: string): { bg: string; text: string } {
  return STATUS_STYLE[status as StatusKey] ?? STATUS_STYLE.todo
}

function StatusBadge({ status }: { status: string }) {
  const s = statusStyle(status)
  const icon = STATUS_ICON[status as StatusKey] ?? 'dot'
  return (
    <span
      className="shrink-0 inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium leading-none uppercase tracking-[0.06em]"
      style={{ background: s.bg, color: s.text }}
    >
      <Icon name={icon} size={10} />
      {STATUS_LABEL[status as StatusKey] ?? status}
    </span>
  )
}

/**
 * A task's steps: every action its sub-agent took, each one you can open — and, once it is being
 * checked, the verification's own steps under their own heading.
 *
 * The task's sub-agents are the ones the server linked to it (`nodeId`). The panel used to take
 * "whatever sub-agent is running", which during verification was the verifier — its `git stash`
 * and `npm test` listed as the task's own steps, with the worker's gone — and in a session that
 * went on to chat, an unrelated sub-agent. A task also records its sub-agent only after an attempt
 * ends, so on a retry its own `delegation_id` names the attempt before; that is said when shown.
 */
function NodeTranscript({ node, sessionId, isRunningLeaf }: {
  node: BlueprintNode; sessionId: string | null; isRunningLeaf: boolean
}) {
  // One string, so the selector's answer only changes when what the panel shows does.
  const linked = useSessionState((st) => {
    const sl = sessionId ? st.slices[sessionId] : undefined
    if (!sl) return '||||'
    let worker: Message | undefined
    let verifier: Message | undefined
    for (const m of sl.messages) {
      if (m.role !== 'subagent' || !m.refId || m.nodeId !== node.id) continue
      if (m.refId.startsWith('verify-')) verifier = m
      else { worker = m; verifier = undefined }     // a verification belongs to the attempt before it
    }
    const act = sl.currentActivity
    // Only a phase announced AFTER the task's last worker is a new attempt: a worker that got stuck
    // leaves its own execute phase current while its task goes to the checks and a block, and no
    // attempt follows.
    const newAttempt = isRunningLeaf && !!act && act.node_id === node.id
      && (act.phase === 'execute' || act.phase === 'escalate') && worker?.status !== 'running'
      && (worker?.refId ?? '') === (act.workerBefore ?? '')
    return [worker?.refId ?? '', worker?.status ?? '', verifier?.refId ?? '', verifier?.status ?? '',
            newAttempt ? '1' : ''].join('|')
  })
  const [workerId, workerStatus, verifierId, verifierStatus, newAttempt] = linked.split('|')
  const delegationId = workerId || node.delegation_id || null
  const workerRunning = workerStatus === 'running'
  const { rows, readError } = useDelegationRows(delegationId, sessionId, workerRunning)
  const verification = useDelegationRows(verifierId || null, sessionId, verifierStatus === 'running')
  return (
    <div
      className="mt-2 max-h-[60vh] overflow-y-auto rounded text-[11px] space-y-1 min-w-0 px-2 py-1.5"
      style={{ background: 'var(--bg)', border: '1px solid var(--border-soft)' }}
    >
      {newAttempt && delegationId && (
        <div className="text-[10px]" style={{ color: 'var(--faint)' }}>
          A new attempt is starting — these are the last attempt's steps.
        </div>
      )}
      {!delegationId ? (
        <div style={{ color: 'var(--faint)' }}>No steps yet.</div>
      ) : readError ? (
        <div style={{ color: 'var(--danger)' }}>This task's steps could not be read — {readError}.</div>
      ) : rows === undefined ? (
        <div style={{ color: 'var(--faint)' }}>Loading…</div>
      ) : rows.length === 0 ? (
        <div style={{ color: 'var(--faint)' }}>{workerRunning ? 'No steps yet.' : 'Nothing was recorded for this attempt.'}</div>
      ) : (
        rows.map((r, i) => <ThreadLine key={threadKey(r, i)} row={r} sessionId={sessionId} />)
      )}
      {verifierId && (
        <div className="pt-1 mt-1 space-y-1 min-w-0" style={{ borderTop: '1px solid var(--border-soft)' }}>
          <div className="eyebrow">Verification{verifierStatus === 'running' ? ' — running' : ''}</div>
          {verification.readError ? (
            <div style={{ color: 'var(--danger)' }}>Its steps could not be read — {verification.readError}.</div>
          ) : verification.rows === undefined ? (
            <div style={{ color: 'var(--faint)' }}>Loading…</div>
          ) : verification.rows.length === 0 ? (
            <div style={{ color: 'var(--faint)' }}>{verifierStatus === 'running' ? 'No steps yet.' : 'Nothing was recorded.'}</div>
          ) : (
            verification.rows.map((r, i) => <ThreadLine key={threadKey(r, i)} row={r} sessionId={sessionId} />)
          )}
        </div>
      )}
    </div>
  )
}

/** Why a check that ran where the task changed nothing does not count — in its own words, never as
 *  "this task wrote it", which for a check like that is false. */
function notProof(reason: string): string {
  return `${reason} — not counted as proof of this task's work`
}

/** What a check ran and what it said — on click, not only in a hover title a touch screen never shows. */
function CheckDetail({ r }: { r: CheckResult }) {
  const target = r.command || r.path || r.url || ''
  const targetLabel = r.command ? 'Command' : r.path ? 'File' : r.url ? 'Address' : ''
  return (
    <div className="mt-1 space-y-1 rounded px-2 py-1.5 text-[11px] min-w-0"
         style={{ background: 'var(--bg)', border: '1px solid var(--border-soft)' }}>
      {r.broken && (r.unjudged
        ? <div style={{ color: 'var(--warn)' }}>Not run, so it was not counted — {r.broken}</div>
        : <div style={{ color: 'var(--warn)' }}>Could not run, so it was not counted — {r.broken}</div>)}
      {r.passed === true && r.not_the_work && !r.self_authored && (
        <div style={{ color: 'var(--muted)' }}>{notProof(r.not_the_work)}</div>
      )}
      {r.self_authored && (
        <div style={{ color: 'var(--muted)' }}>
          This task wrote this check itself, so a pass of it is not counted as independent proof — {r.self_authored}.
        </div>
      )}
      {r.type === 'verdict' && (
        <div style={{ color: 'var(--muted)' }}>
          The verifier's judgement of this milestone's own promise, made when every task under it was done.
        </div>
      )}
      {target && (
        <div className="min-w-0">
          <div className="eyebrow">{targetLabel}</div>
          <pre className="sys whitespace-pre-wrap break-words" style={{ color: 'var(--muted)' }}>{target}</pre>
        </div>
      )}
      <div className="min-w-0">
        <div className="eyebrow">Output</div>
        <pre className="sys whitespace-pre-wrap break-words max-h-64 overflow-auto" style={{ color: 'var(--muted)' }}>
          {r.output || (r.passed ? '(passed — nothing to report)' : '(no output was recorded)')}
        </pre>
      </div>
    </div>
  )
}

// Phase stepper — the build's four stages: Scope / Components / Plan / Run
type StepState = 'done' | 'active' | 'pending'

function PhaseStep({
  num,
  label,
  state,
  counter,
}: {
  num: number
  label: string
  state: StepState
  counter?: string
}) {
  const isDone = state === 'done'
  const isActive = state === 'active'
  return (
    <div className="flex items-center gap-1.5">
      <span
        className="flex items-center justify-center text-[10px] font-bold leading-none"
        style={{
          width: 18,
          height: 18,
          background: isDone
            ? 'var(--success-bg)'
            : isActive
            ? 'var(--accent-soft)'
            : 'var(--border-soft)',
          color: isDone
            ? 'var(--success)'
            : isActive
            ? 'var(--accent)'
            : 'var(--faint)',
        }}
      >
        {isDone ? <Icon name="check" size={9} /> : num}
      </span>
      <span
        className="text-[11px] font-medium"
        style={{
          color: isDone
            ? 'var(--success)'
            : isActive
            ? 'var(--text)'
            : 'var(--faint)',
        }}
      >
        {label}
      </span>
      {(isActive || isDone) && counter && (
        <span
          className="text-[10px] tabular-nums"
          style={{ color: isDone ? 'var(--success)' : 'var(--accent)' }}
        >
          {counter}
        </span>
      )}
    </div>
  )
}

function StepDivider() {
  return (
    <div
      className="flex-1 h-px mx-1"
      style={{ background: 'var(--border-soft)', minWidth: 12 }}
    />
  )
}

export function BlueprintPanel({ onStartProject }: { onStartProject?: () => void } = {}) {
  const nodes = useBlueprint((s) => s.nodes)
  const planRecord = useBlueprint((s) => s.plan)
  const rows = flattenTree(nodes)
  const allPending = useBlocked((s) => s.pending)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [openCheck, setOpenCheck] = useState<string | null>(null)   // `${node.id}:${index}`
  const [taskInput, setTaskInput] = useState('')
  const [actionRunning, setActionRunning] = useState(false)
  const [decomposeBusy, setDecomposeBusy] = useState<Set<string>>(new Set())
  const [resetBusy, setResetBusy] = useState<Set<string>>(new Set())

  // Components (project-scoped) → componentsComplete. The backend derives the same phase from
  // disk; this only decides which button shows.
  const projectId = useProjects((s) => s.selectedId)
  const components = useComponents((s) => s.components)
  useEffect(() => { if (projectId) useComponents.getState().load(projectId) }, [projectId])
  const componentsComplete = components.length > 0

  // The deterministic plan review for a ready tree (errors block Run plan; warnings inform)
  const [review, setReview] = useState<PlanReviewResult | null>(null)

  // Scope dims / unified ProjectSpec → scopeComplete / scopeStarted
  const dimensions = useScope((s) => s.dimensions)
  const spec = useScope((s) => s.spec)
  const specActive = !!spec?.active
  const specConfirmed = !!spec?.confirmed
  const ledgerActive = !specActive && useScope((s) => s.ledger.active)
  const ledgerConfirmed = !specActive && useScope((s) => s.ledger.confirmed)
  const { filled, total: scopeTotal } = scopeProgress(dimensions)
  const scopeComplete = specActive ? specConfirmed : (scopeTotal > 0 && filled === scopeTotal)
  const scopeStarted = specActive || filled > 0 || ledgerActive
  const missingDims = (specActive || ledgerActive) ? [] : dimensions.filter((d) => d.status !== 'covered' && d.status !== 'skipped')

  // Session status → running flag
  const selectedId = useSessions((s) => s.selectedId)
  // Only this session's questions: two task trees share ids ('01-architecture' is in eight plans on
  // this machine), so a card from another session would sit on whichever task happened to match.
  const pending = allPending.filter((p) => !p.session_id || p.session_id === selectedId)
  const pauseArmed = useQueue((s) => (selectedId ? s.pauseAfterTask.includes(selectedId) : false))
  const sessionStatus = useSessions((s) =>
    s.sessions.find((x) => x.id === s.selectedId)?.status ?? ''
  )
  const sessionRunning = sessionStatus === 'running'
  // The task the run is on, by the run's own activity: only it blinks (lib/status planBoxState).
  const currentNodeId = useSessionState((st) => (selectedId ? st.slices[selectedId]?.currentActivity?.node_id ?? null : null))
  // Waiting in the queue to run the plan — the engine's own next round, or a press of Run plan — is
  // not a plan ready to be started: offering Run plan there queued it twice. Only while it really is
  // in the queue: a queued item removed from the Queue panel leaves the status at "queued".
  const sessionQueued = useQueue((s) => sessionStatus === 'queued' && !!selectedId
    && s.items.some((i) => i.session_id === selectedId))

  // Nodes → in_progress leaf check + blocked pending
  const leaves = nodes.filter((n) => n.children.length === 0)
  const runningLeaf = leaves.find((n) => n.status === 'in_progress') ?? null
  // A3: running is determined by session status only.
  // A stale in_progress leaf after a crash (session done/error, queue empty) must NOT lock the
  // phase at 'running'. Dropping || anyInProgress means the phase falls to plan_ready → "Run
  // planen" (which calls reset_for_rerun to reset the stale leaf + resume).
  const running = sessionRunning || sessionQueued
  const blocked = pending.length > 0

  // The task that starts running opens, once — when a different task starts. It used to re-open on
  // every plan update (several a minute), snapping any other task you had opened shut and making the
  // running one impossible to close. Its steps keep themselves current (NodeTranscript).
  const lastAutoOpened = useRef<string | null>(null)
  useEffect(() => {
    const id = runningLeaf?.id ?? null
    if (id && id !== lastAutoOpened.current) setExpandedId(id)
    lastAutoOpened.current = id
  }, [runningLeaf?.id])

  const { done, total } = planProgress(nodes)

  const phase = projectPhase({
    scopeComplete,
    scopeStarted,
    nodes,
    running,
    blocked,
    // Spec-backed planning has no separate Components step (components are declared inside submit_plan).
    componentsComplete: specActive ? true : componentsComplete,
    plan: planRecord,
  })

  useEffect(() => {
    // fetch the review whenever a tree is ready to run — it decides Run vs Continue planning
    let stale = false
    if (phase === 'plan_ready' && selectedId) {
      api.planReview(selectedId).then((r) => { if (!stale && r.ok && r.review) setReview(r.review) })
    } else if (phase !== 'plan_ready') {
      setReview(null)
    }
    return () => { stale = true }
  }, [phase, selectedId, nodes.length])

  // Stepper step states
  function scopeStepState(): StepState {
    if (phase === 'no_project') return 'active'
    if (phase === 'scoping') return 'active'
    return 'done'
  }
  function componentsStepState(): StepState {
    if (phase === 'no_project' || phase === 'scoping') return 'pending'
    if (phase === 'components') return 'active'
    return 'done'
  }
  function planStepState(): StepState {
    if (phase === 'no_project' || phase === 'scoping' || phase === 'components') return 'pending'
    if (phase === 'scope_done') return 'active'
    return 'done'
  }
  function runStepState(): StepState {
    // The Run step is 'done' ONLY when every node in the plan is done — not when the session
    // run-status is 'done'. A finished session with remaining todo/blocked nodes must show 'active'
    // (or 'pending' if the plan hasn't started), never 'done'.
    // …and not when every task is done either: 'done' is the phase's own word, which also needs every
    // milestone judged and holding. A green Run step above "'Milestone' does not hold" contradicted it.
    if (phase === 'done') return 'done'
    if (phase === 'running' || phase === 'blocked' || phase === 'plan_ready') return 'active'
    return 'pending'
  }

  // Live counter per step
  function scopeCounter(): string | undefined {
    if (phase === 'scoping') return `${filled}/${scopeTotal}`
    return undefined
  }
  function runCounter(): string | undefined {
    // Show honest done/total across ALL nodes whenever the plan tree exists.
    // This surfaces real progress even when the session run-status is 'done' but tasks remain.
    if (total > 0) return `${done} / ${total}`
    return undefined
  }

  function handleToggleExpand(rowId: string) {
    setExpandedId((cur) => (cur === rowId ? null : rowId))
  }

  async function handlePlanTask() {
    const sessionId = selectedId
    if (!sessionId) return
    const text = taskInput.trim()
    if (!text) return
    setActionRunning(true)
    try {
      await api.enqueueTask(sessionId, text, '', false, 'grundig', true, 'plan-task')
      useToasts.getState().push('Task planning started', 'success')
      setTaskInput('')
    } finally {
      setActionRunning(false)
    }
  }

  // ONE neutral message for every project-build phase: the ENGINE resolves the phase from disk
  // and injects that phase's instruction. The old per-button texts ("now write the task tree…")
  // could contradict the phase the model was actually in — that contradiction produced a one-node
  // plan. The button text can never steer the model again.
  async function handleContinueBuild(toast: string) {
    const sessionId = selectedId
    if (!sessionId) return
    setActionRunning(true)
    try {
      await api.enqueueTask(sessionId, 'Continue the project build.', '', false, 'grundig', true, 'project-build')
      useToasts.getState().push(toast, 'success')
    } finally {
      setActionRunning(false)
    }
  }

  async function handleRunPlan(override = false) {
    const sessionId = selectedId
    if (!sessionId) return
    setActionRunning(true)
    try {
      const r = await api.runPlan(sessionId, override)
      if (r.blocked && r.review) {
        // the deterministic gate refused: show the problems instead of pretending we started
        setReview(r.review)
        useToasts.getState().push('The plan review found problems — see the list above the tree', 'error')
      } else if (r.already_queued) {
        // Nothing new was queued — a run of this plan is already waiting or under way. Its decision
        // cards still stand.
        useToasts.getState().push('This plan is already queued to run', 'info')
      } else {
        // The run withdraws the card of every task it takes back (blocked_task_resolved), so the
        // cards left are the ones it did not: a task broken down by hand, or a run still queued
        // behind another session's. Read them back rather than clearing — and a card the server
        // forgot across a restart goes with that read.
        // The check reads live state: `selectedId` here is this render's copy of the same value,
        // so comparing them was always true — and another session's cards landed on this screen.
        useBlocked.getState().sync(sessionId, () => useSessions.getState().selectedId === sessionId)
        useToasts.getState().push('Plan started', 'success')
      }
    } finally {
      setActionRunning(false)
    }
  }

  async function handleDecompose(nodeId: string) {
    const sessionId = selectedId
    if (!sessionId) return
    if (decomposeBusy.has(nodeId)) return
    setDecomposeBusy((prev) => new Set(prev).add(nodeId))
    useToasts.getState().push('Breaking down…', 'info')
    try {
      const res = await api.decomposeTask(sessionId, nodeId)
      if (res && res.ok === false) {
        useToasts.getState().push((res as any).error || 'Could not break down task', 'error')
      } else {
        useToasts.getState().push('Task broken down', 'success')
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      useToasts.getState().push(`Could not break down task${msg ? ': ' + msg : ''}`, 'error')
    } finally {
      setDecomposeBusy((prev) => { const s = new Set(prev); s.delete(nodeId); return s })
    }
  }

  // Put ONE task back in line. Not Run plan: that revives every blocked leaf and starts a run.
  // This marks a single task todo and leaves the queue alone — the next run's walk reaches it in
  // plan order, which is what you want for a task that blocked hours ago or one you want redone.
  async function handleReset(nodeId: string) {
    const sessionId = selectedId
    if (!sessionId) return
    if (resetBusy.has(nodeId)) return
    setResetBusy((prev) => new Set(prev).add(nodeId))
    try {
      const res = await api.resetTask(sessionId, nodeId)
      if (res && res.ok === false) {
        useToasts.getState().push(res.error || 'Could not reset task', 'error')
      } else {
        useToasts.getState().push('Task back in line', 'success')
        await useBlueprint.getState().load(sessionId)
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      useToasts.getState().push(`Could not reset task${msg ? ': ' + msg : ''}`, 'error')
    } finally {
      setResetBusy((prev) => { const s = new Set(prev); s.delete(nodeId); return s })
    }
  }

  // Guide text per phase (shown under the phase button)
  const GUIDE: Record<string, string> = {
    no_project: 'Step 1 of 4 — describe the project to start the scope phase',
    scoping: 'Step 1 of 4 — the agent is gathering scope information',
    components: 'Step 2 of 4 — scope is complete, draw the component boundaries',
    scope_done: 'Step 3 of 4 — components are drawn, write the complete task tree',
    plan_ready: 'Step 4 of 4 — the plan is reviewed and ready to run',
    running: 'Step 4 of 4 — the plan is running',
    blocked: 'Step 4 of 4 — waiting for your decision to continue',
    done: 'All tasks complete',
  }

  // The plan review gate is the one place 'plan_ready' still needs Continue instead of Run plan —
  // the deterministic review found a problem, and Run plan itself refuses until it is waived.
  const reviewHasErrors = phase === 'plan_ready' && !!review && !review.ok

  // One control for every project-build phase (scoping / components / scope_done, plus plan_ready
  // when the review rejects the tree): the four old phase-named buttons — Continue scoping, Draw
  // the components, Generate plan, Continue planning — all sent the identical neutral text via
  // handleContinueBuild, so they were one action wearing four names. `extraClass` only adjusts
  // layout: full-width alone (the three earlier phases) vs. sharing a row with Run anyway.
  const continueButton = (extraClass = 'w-full md:w-auto') => (
    <Button
      variant="primary"
      size="sm"
      disabled={actionRunning}
      onClick={() => handleContinueBuild('Continuing the build')}
      className={`${extraClass} min-h-[44px] md:min-h-0`}
    >
      <Icon name="play" size={12} />
      Continue
    </Button>
  )

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 min-h-0 overflow-y-auto">
      {/* Header */}
      <div className="eyebrow px-4 py-2 border-b border-[var(--border)]">
        Plan — task tree for the active session
      </div>

      {/* Phase stepper */}
      <div
        className="flex flex-wrap items-center gap-y-1 px-4 py-2.5 border-b"
        style={{ borderColor: 'var(--border-soft)', background: 'var(--panel)' }}
      >
        {specActive ? (
          <>
            <PhaseStep
              num={1}
              label="Interview"
              state={scopeStepState()}
              counter={spec?.items ? `${spec.items.filter((i) => i.status !== 'dropped').length}` : undefined}
            />
            <StepDivider />
            <PhaseStep
              num={2}
              label="Plan"
              state={planStepState()}
            />
            <StepDivider />
            <PhaseStep
              num={3}
              label="Run"
              state={runStepState()}
              counter={runCounter()}
            />
          </>
        ) : (
          <>
            <PhaseStep
              num={1}
              label="Scope"
              state={scopeStepState()}
              counter={scopeCounter()}
            />
            <StepDivider />
            <PhaseStep
              num={2}
              label="Components"
              state={componentsStepState()}
              counter={componentsComplete ? String(components.length) : undefined}
            />
            <StepDivider />
            <PhaseStep
              num={3}
              label="Plan"
              state={planStepState()}
            />
            <StepDivider />
            <PhaseStep
              num={4}
              label="Run"
              state={runStepState()}
              counter={runCounter()}
            />
          </>
        )}
      </div>

      {/* SpecCard (unified planner) or legacy ScopeCard */}
      {specActive ? <SpecCard /> : <ScopeCard />}

      {/* Cockpit — live two-column view shown only while the session is running */}
      {selectedId && (
        <PlanCockpit sessionId={selectedId} sessionRunning={sessionRunning} />
      )}

      {/* Task tree */}
      {rows.length === 0 && specActive ? (
        <div className="mx-auto w-full max-w-md px-6 py-8">
          {specConfirmed
            ? <EmptyState title="Designing the task plan"
                          hint="The Project Spec is confirmed. Continue generates the complete task tree from it; nothing is built until you run the plan." />
            : <EmptyState title="Scoping the project with you"
                          hint="Glyph is asking focused questions in the chat to cover every corner of your project. The task tree is generated once you confirm the spec." />}
        </div>
      ) : rows.length === 0 && ledgerActive ? (
        <div className="mx-auto w-full max-w-md px-6 py-8">
          {ledgerConfirmed
            ? <EmptyState title="The task tree is next"
                          hint="The requirements are confirmed. Continue writes the task tree from them; nothing is built until you run the plan." />
            : <EmptyState title="Gathering the requirements"
                          hint="Glyph asks one project area at a time in the chat. The task tree is written once you confirm them." />}
        </div>
      ) : rows.length === 0 ? (
        <div className="mx-auto w-full max-w-md px-6 py-8 space-y-4">
          <EmptyState
            title="No plan yet"
            hint="Plan any task into a step-by-step task tree, or scope a brand-new project."
          />

          {/* PRIMARY — plan any task */}
          <Card className="p-4 space-y-2.5">
            <SectionHeader>Plan this task</SectionHeader>
            <Field
              label="Task"
              hint="Describe a task — the agent breaks it into a task tree and works through it one step at a time. Great for big sweeps (fix all errors, refactor everything)."
            >
              <Input
                type="text"
                value={taskInput}
                onChange={(e) => setTaskInput(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') handlePlanTask() }}
                placeholder="e.g. Fix all the parse errors across every file"
              />
            </Field>
            <Button
              variant="primary"
              size="sm"
              disabled={actionRunning || !taskInput.trim()}
              onClick={handlePlanTask}
              className="w-full md:w-auto min-h-[44px] md:min-h-0"
            >
              <Icon name="list" size={12} />
              Plan this task
            </Button>
          </Card>

          {/* SECONDARY — a brand-new project gets its own flow: one line was never enough to
              describe a project, and the old path dropped you straight into eight clarify questions. */}
          <Card className="p-4 space-y-2.5">
            <SectionHeader>Build a new project</SectionHeader>
            <p className="text-xs" style={{ color: 'var(--muted)' }}>
              Start from scratch. You describe it in your own words, review the scope Glyph reads out
              of it, and then it draws the components and writes the plan.
            </p>
            <Button
              variant="subtle"
              size="sm"
              disabled={actionRunning || !onStartProject}
              onClick={onStartProject}
              className="w-full md:w-auto min-h-[44px] md:min-h-0"
            >
              <Icon name="play" size={12} />
              Build a new project
            </Button>
          </Card>
        </div>
      ) : (
        <div data-plan-list="" className="p-4 space-y-1">
          {rows.map(({ node, depth }) => {
            const isInProgress = node.status === 'in_progress'
            const blockedEntry = pending.find((b) => b.task_id === node.id)
            const isExpanded = expandedId === node.id
            const isRunningLeaf = !!runningLeaf && runningLeaf.id === node.id && sessionRunning
            const hasTranscript = !!node.delegation_id || isRunningLeaf
            // A real button when there is something to open — focusable, and Enter/Space open it —
            // and a plain block when there is not, so nothing claims to be a control that does nothing.
            const HeaderTag = hasTranscript ? 'button' : 'div'
            const isLeaf = node.children.length === 0
            const canDecompose = isLeaf && !isInProgress && (node.status === 'todo' || node.status === 'blocked')
            const warnLarge = isLeaf && looksLarge(node)
            // The plan rail's pixel box (lib/status): it blinks only while the session really runs,
            // so a task a crash left in progress does not pretend to be worked on.
            const box = planBoxState(node.status, { current: node.id === currentNodeId, running: sessionRunning, leaf: isLeaf })
            const framed = isLeaf && (box === 'running' || box === 'in_progress')

            return (
              <div
                key={node.id}
                data-plan-row={node.id}
                className={`px-3 py-2 border ${framed ? 'border-[var(--border-soft)]' : 'border-transparent'}`}
                style={{
                  marginLeft: depth * 16,
                  background: 'var(--panel)',
                }}
              >
                <HeaderTag
                  {...(hasTranscript
                    ? { type: 'button' as const, onClick: () => handleToggleExpand(node.id), 'aria-expanded': isExpanded }
                    : {})}
                  className={`g-row flex flex-wrap items-center gap-2 min-w-0 w-full text-left ${hasTranscript ? 'cursor-pointer select-none' : ''}`}
                >
                  {/* The box blinks, not the card: the card holds the task's steps, and a whole
                      card fading in and out is unreadable once you open one. */}
                  <PlanBox state={box} />
                  {/* `basis-48`, not `flex-1`'s zero basis: with a zero basis the badges and a long
                      `after` list always "fit" beside the title, so the row never wrapped and the
                      title was squeezed to one letter per line. Now they wrap below it instead. */}
                  <span data-plan-title="" className={`grow basis-48 text-sm font-medium break-words min-w-0 ${node.status === 'cancelled' ? 'line-through opacity-60' : ''}`}>{node.title}</span>
                  {warnLarge && (
                    <span
                      className="shrink-0 inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium leading-none"
                      style={{ background: 'var(--warning-bg)', color: 'var(--warning)' }}
                      title="This task looks large — consider breaking it down"
                    >
                      ⚠ looks large
                    </span>
                  )}
                  {node.added_by === 'coordinator' && (
                    <span data-added-by="" className="shrink-0 px-1.5 py-0.5 text-[10px] leading-none"
                          style={{ background: 'var(--border-soft)', color: 'var(--muted)' }}
                          title="Glyph added this task while the plan ran; it skipped plan review">
                      added during the run
                    </span>
                  )}
                  {hasTranscript && (
                    <span style={{ color: 'var(--faint)' }} className="shrink-0 text-[10px]">
                      {isExpanded ? '▲' : '▼'}
                    </span>
                  )}
                  {afterLabel(node) && (
                    <span data-after="" style={{ color: 'var(--faint)' }} className="min-w-0 max-w-full truncate text-[10px]"
                          title={afterLabel(node)}>
                      {afterLabel(node)}
                    </span>
                  )}
                  <StatusBadge status={node.status} />
                </HeaderTag>
                {canDecompose && (
                  <div className="mt-1">
                    <Button
                      variant="subtle"
                      size="sm"
                      disabled={decomposeBusy.has(node.id)}
                      onClick={(e) => { e.stopPropagation(); handleDecompose(node.id) }}
                    >
                      Break down
                    </Button>
                  </div>
                )}

                {node.acceptance && (
                  <div className="mt-0.5 text-[11px] truncate" style={{ color: 'var(--faint)' }}>
                    {node.acceptance}
                  </div>
                )}

                {node.report_line && (
                  <div data-report-line="" className="mt-0.5 text-[11px] truncate" style={{ color: 'var(--muted)' }}
                       title={node.report_line}>
                    {node.report_line}
                  </div>
                )}

                {node.status === 'cancelled' && node.cancel_reason && (
                  <div data-cancel-reason="" className="mt-0.5 text-[11px]" style={{ color: 'var(--faint)' }}>
                    Cancelled: {node.cancel_reason}
                  </div>
                )}

                {/* Per-check accept-runner results — pills with state styling */}
                {node.check_results && node.check_results.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {node.check_results.map((r, i) => {
                      // Structural checks (file_exists/file_contains) are non-blocking → ⚠ warning
                      // Functional checks (command/http_ok) that fail are blocking → ✗ danger
                      // A check that could not run (`broken`) or was skipped (passed null) is neither:
                      // it did not count against the task, so it must not read as a red failure.
                      const isStructural = r.type === 'file_exists' || r.type === 'file_contains'
                      const warn = { bg: 'var(--warning-bg, var(--accent-soft))', text: 'var(--warning, var(--accent))' }
                      const elsewhere = !r.self_authored && !!r.not_the_work
                      const pillStyle: { bg: string; text: string } = r.passed && (r.self_authored || elsewhere)
                        ? { bg: 'var(--border-soft)', text: 'var(--muted)' }
                        : r.passed
                        ? { bg: 'var(--success-bg)', text: 'var(--success)' }
                        : r.broken || isStructural
                        ? warn
                        : r.passed == null
                        ? { bg: 'var(--border-soft)', text: 'var(--faint)' }
                        : { bg: 'var(--danger-bg)', text: 'var(--danger)' }
                      const pillIcon: IconName = r.passed ? 'check' : 'alert'
                      // A green check this task wrote itself passed — and did not count. Shown as its
                      // own thing, so a pill that settled nothing does not read as proof.
                      const pillLabel = r.passed && r.self_authored ? `✓ ${r.name} (its own)`
                        : r.passed && elsewhere ? `✓ ${r.name} (not proof)`
                        : r.passed ? `✓ ${r.name}`
                        : r.broken && r.unjudged ? `⚠ ${r.name} could not be judged`
                        : r.broken ? `⚠ ${r.name} could not run`
                        : isStructural ? `⚠ ${r.name}`
                        : r.passed == null ? `~ ${r.name}`
                        : `✗ ${r.name}`
                      const pillTitle = r.broken ? `Not counted against the task — ${r.broken}`
                        : r.passed && r.self_authored ? `Not independent proof — ${r.self_authored}`
                        : r.passed && elsewhere ? notProof(r.not_the_work as string)
                        : !r.passed && r.output ? r.output : undefined
                      const key = `${node.id}:${i}`
                      return (
                        <button
                          type="button"
                          key={i}
                          title={pillTitle}
                          aria-expanded={openCheck === key}
                          onClick={(e) => { e.stopPropagation(); setOpenCheck(openCheck === key ? null : key) }}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium leading-none"
                          style={{ background: pillStyle.bg, color: pillStyle.text }}
                        >
                          <Icon name={pillIcon} size={9} />
                          {pillLabel}
                        </button>
                      )
                    })}
                  </div>
                )}
                {node.check_results && openCheck?.startsWith(`${node.id}:`) && (() => {
                  const r = node.check_results[Number(openCheck.slice(node.id.length + 1))]
                  return r ? <CheckDetail r={r} /> : null
                })()}

                {/* Blocked task actions — live block waiting for resolution */}
                {blockedEntry && (
                  <div className="mt-2 space-y-1.5">
                    <div className="text-xs whitespace-pre-wrap" style={{ color: 'var(--danger)' }}>
                      {blockedEntry.feedback}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      <Button
                        variant="subtle"
                        size="sm"
                        onClick={() => useBlocked.getState().resolve(blockedEntry.id, 'retry')}
                      >
                        Retry
                      </Button>
                      <Button
                        variant="subtle"
                        size="sm"
                        disabled={decomposeBusy.has(blockedEntry.task_id)}
                        onClick={async () => {
                          const nid = blockedEntry.task_id
                          setDecomposeBusy((prev) => new Set(prev).add(nid))
                          useToasts.getState().push('Breaking down…', 'info')
                          try {
                            const res = await useBlocked.getState().resolve(blockedEntry.id, 'decompose')
                            if (res.ok) useToasts.getState().push('Task broken down', 'success')
                          } finally {
                            setDecomposeBusy((prev) => { const s = new Set(prev); s.delete(nid); return s })
                          }
                        }}
                      >
                        Break down
                      </Button>
                      <Button
                        variant="subtle"
                        size="sm"
                        onClick={() => useBlocked.getState().resolve(blockedEntry.id, 'skip')}
                      >
                        Skip
                      </Button>
                      <Button
                        variant="subtle"
                        size="sm"
                        onClick={() => useBlocked.getState().resolve(blockedEntry.id, 'fix')}
                      >
                        I'll fix it myself
                      </Button>
                    </div>
                  </div>
                )}

                {/* Put this one task back in line. Offered on anything that is not already
                    waiting its turn: blocked while nobody was watching, finished and worth doing
                    again — and in_progress when no run is going, which is what a node looks like
                    after Glyph is restarted mid-task. That last one was excluded on the first cut
                    and a user hit it within the hour: the node says in_progress forever, and the
                    one control that would clear it was hidden. The server has always allowed it;
                    it refuses only while the SESSION is running, which is the case below. */}
                {!blockedEntry
                  && (node.status === 'blocked' || node.status === 'done' || node.status === 'cancelled'
                      || (node.status === 'in_progress' && !sessionRunning)) && (
                  <div className="mt-2">
                    <Button
                      variant="subtle"
                      size="sm"
                      disabled={resetBusy.has(node.id)}
                      onClick={() => handleReset(node.id)}
                      title="Mark this task todo — the next run picks it up in plan order"
                    >
                      Reset
                    </Button>
                  </div>
                )}

                {/* The task's steps, each one openable */}
                {isExpanded && hasTranscript && (
                  <NodeTranscript node={node} sessionId={selectedId} isRunningLeaf={isRunningLeaf} />
                )}
              </div>
            )
          })}
        </div>
      )}

      {/* Phase-button footer */}
      <div
        className="mt-auto px-4 py-3 border-t"
        style={{ borderColor: 'var(--border-soft)', background: 'var(--panel)' }}
      >
        {/* no_project: the empty-state cards above own the "plan a task / build a project"
            choice while the tree is empty, so we don't duplicate the project input here. */}
        {phase === 'no_project' && rows.length > 0 && (
          <Button
            variant="primary"
            size="sm"
            disabled={actionRunning || !onStartProject}
            onClick={onStartProject}
            className="w-full md:w-auto min-h-[44px] md:min-h-0"
          >
            <Icon name="play" size={12} />
            Plan project
          </Button>
        )}

        {phase === 'scoping' && (
          <div className="space-y-1.5">
            {continueButton()}
            {missingDims.length > 0 && (
              <p className="text-[10px]" style={{ color: 'var(--faint)' }}>
                Missing: {missingDims.map((d) => d.label).join(', ')}
              </p>
            )}
          </div>
        )}

        {phase === 'components' && continueButton()}

        {phase === 'scope_done' && continueButton()}

        {phase === 'plan_ready' && (
          <div className="space-y-2">
            {review && review.problems.length > 0 && (
              <div className="space-y-1">
                {review.problems.map((pr, i) => (
                  <p key={i} className="text-[11px]" style={{
                    color: pr.severity === 'error' ? 'var(--danger)' : 'var(--warn)' }}>
                    {pr.severity === 'error' ? '✕' : '⚠'} {pr.message}
                  </p>
                ))}
              </div>
            )}
            {reviewHasErrors ? (
              <div className="flex flex-wrap gap-2">
                {continueButton('')}
                {/* the explicit human waiver — never the default */}
                <Button
                  variant="subtle"
                  size="sm"
                  disabled={actionRunning}
                  onClick={() => handleRunPlan(true)}
                  className="min-h-[44px] md:min-h-0"
                >
                  Run anyway
                </Button>
              </div>
            ) : (
              <Button
                variant="primary"
                size="sm"
                disabled={actionRunning}
                onClick={() => handleRunPlan()}
                className="w-full md:w-auto min-h-[44px] md:min-h-0"
              >
                <Icon name="refresh" size={12} />
                Run plan
              </Button>
            )}
          </div>
        )}

        {phase === 'running' && (
          <div className="flex flex-col md:flex-row md:items-center gap-2 w-full md:w-auto">
          <Button variant="primary" size="sm" disabled className="w-full md:w-auto min-h-[44px] md:min-h-0">
            <Icon name="hourglass" size={12} />
            {sessionRunning ? 'Running…' : 'Queued…'}
          </Button>
          {/* Only while a plan TASK is actually running. `phase === 'running'` comes from the
              session's status alone, so it is true for a scope turn, a components turn and an
              ordinary chat — none of which reach `execute_plan`, so arming there promised a pause
              that could never happen. An in-progress leaf is the honest signal that there is
              something to pause. */}
          {runningLeaf && (
          <Button
            variant="subtle"
            size="sm"
            onClick={async () => {
              if (!selectedId) return
              const q = useQueue.getState()
              if (pauseArmed) {
                await q.cancelPauseAfterTask(selectedId)
              } else {
                await q.armPauseAfterTask(selectedId)
                useToasts.getState().push('Will pause when this task finishes', 'success')
              }
            }}
            className="w-full md:w-auto min-h-[44px] md:min-h-0"
            title="Stops when the running task finishes — not mid-task. Run plan continues from there."
          >
            <Icon name="hourglass" size={12} />
            {pauseArmed ? 'Pausing after this task — cancel' : 'Pause after this task'}
          </Button>
          )}
          </div>
        )}

        {phase === 'blocked' && (
          <div className="flex flex-col gap-2 md:flex-row md:items-center">
            <p className="text-sm" style={{ color: 'var(--danger)' }}>
              {blockedFooter(nodes, pending.length, planRecord)}
            </p>
            {/* Escape hatch: a blocked plan must NEVER be a dead-end. Run plan revives blocked leaves
                (reset_for_rerun) and retries, even if a per-task prompt's approval has expired. */}
            <Button
              variant="primary"
              size="sm"
              disabled={actionRunning}
              onClick={() => handleRunPlan()}
              className="w-full md:w-auto min-h-[44px] md:min-h-0"
            >
              <Icon name="refresh" size={12} />
              Run plan
            </Button>
          </div>
        )}

        {phase === 'done' && (
          <div className="flex items-center gap-3">
            <span
              className="inline-flex items-center gap-1.5 text-sm font-medium"
              style={{ color: 'var(--success)' }}
            >
              <Icon name="check" size={14} />
              Done ✓
            </span>
            <Button
              variant="subtle"
              size="sm"
              disabled={actionRunning || !onStartProject}
              onClick={onStartProject}
            >
              Plan new
            </Button>
          </div>
        )}

        {/* Step guide */}
        <p className="mt-1.5 text-[10px]" style={{ color: 'var(--faint)' }}>
          {phase === 'blocked' ? blockedGuide(nodes, pending.length, planRecord) : GUIDE[phase]}
        </p>
      </div>
    </main>
  )
}
