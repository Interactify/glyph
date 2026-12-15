import { useEffect, useState } from 'react'
import { useSessions, useSessionFlags } from '../store/sessions'
import { useComposer } from '../store/composer'
import { useLivingPlan, livingPlanProgress } from '../store/livingPlan'
import { confirmAction } from '../store/confirm'
import type { LivingPlanMilestone } from '../lib/api'
import { Button, Card, INPUT } from './ui'
import { Icon } from './Icon'

const STATUS_STYLE: Record<string, string> = {
  done: 'text-[var(--success)] border-[var(--success)]',
  in_progress: 'text-[var(--accent)] border-[var(--accent)]',
  todo: 'text-[var(--faint)] border-[var(--border)]',
  skipped: 'text-[var(--faint)] border-[var(--border)] line-through',
}

/**
 * Clean, lightweight Living Plan view:
 * - Rolling-wave milestones (only the active milestone is broken into concrete tasks)
 * - Direct inline editing before start, interactive task checkboxes, "Pause after each milestone"
 * - One-click "Approve & start" / "Continue plan" driving the main model + parallel `delegate` workers
 */
export function LivingPlanPanel({
  sessionId: propSessionId,
  onSwitchToChat,
}: {
  sessionId?: string | null
  onSwitchToChat?: () => void
}) {
  const selectedId = useSessions((s) => s.selectedId)
  const sessionId = propSessionId ?? selectedId
  const session = useSessions((s) => (sessionId ? s.sessions.find((x) => x.id === sessionId) : undefined))
  const { planMode } = useSessionFlags(sessionId ?? null)
  const setPlanMode = useComposer((s) => s.setPlanMode)

  const plan = useLivingPlan((s) => (sessionId ? s.bySession[sessionId] : null))
  const starting = useLivingPlan((s) => (sessionId ? Boolean(s.starting[sessionId]) : false))
  const load = useLivingPlan((s) => s.load)
  const save = useLivingPlan((s) => s.save)
  const toggleTask = useLivingPlan((s) => s.toggleTask)
  const togglePause = useLivingPlan((s) => s.togglePause)
  const start = useLivingPlan((s) => s.start)
  const remove = useLivingPlan((s) => s.remove)

  const [editing, setEditing] = useState(false)
  const [draftGoal, setDraftGoal] = useState('')
  const [draftMilestones, setDraftMilestones] = useState<LivingPlanMilestone[]>([])

  useEffect(() => {
    if (sessionId) void load(sessionId)
  }, [sessionId, load])

  useEffect(() => {
    setEditing(false)
  }, [sessionId])

  if (!sessionId) {
    return (
      <div className="p-6 text-xs text-[var(--faint)]">
        Select or start a conversation to create a plan.
      </div>
    )
  }

  const running = session?.status === 'running' || session?.status === 'queued'

  if (!plan || plan.milestones.length === 0) {
    return (
      <div className="p-6 max-w-2xl mx-auto space-y-4">
        <Card className="p-5 space-y-3">
          <div className="flex items-center gap-2 text-sm font-medium text-[var(--text)]">
            <Icon name="list" size={15} />
            Living Plan
          </div>
          <p className="text-xs text-[var(--muted)] leading-relaxed">
            Turn on Plan mode to draft a lightweight rolling-wave plan before coding: a short goal,
            3–5 milestones, and concrete parallel tasks only for Milestone 1. Later milestones are
            planned from real code once earlier ones land.
          </p>
          <div className="flex flex-wrap items-center gap-2 pt-1">
            {!planMode ? (
              <Button
                variant="primary"
                onClick={async () => {
                  await setPlanMode(sessionId, true)
                  onSwitchToChat?.()
                }}
              >
                Turn on Plan mode
              </Button>
            ) : (
              <span className="text-xs text-[var(--accent)]">
                Plan mode is on — describe what you want to build in Chat.
              </span>
            )}
          </div>
        </Card>
      </div>
    )
  }

  const prog = livingPlanProgress(plan)
  const pct = prog.milestonesTotal > 0 ? Math.round((prog.milestonesDone / prog.milestonesTotal) * 100) : 0

  const beginEdit = () => {
    setDraftGoal(plan.goal)
    setDraftMilestones(plan.milestones.map((m) => ({ ...m, tasks: m.tasks.map((t) => ({ ...t })) })))
    setEditing(true)
  }

  const saveEdit = async () => {
    const ok = await save(sessionId, { goal: draftGoal, milestones: draftMilestones })
    if (ok) setEditing(false)
  }

  const handleStart = async () => {
    const ok = await start(sessionId)
    if (ok) onSwitchToChat?.()
  }

  const handleClear = async () => {
    const ok = await confirmAction({
      title: 'Clear this plan?',
      body: 'This removes the Living Plan for this conversation. Your code and git commits stay untouched.',
      confirmLabel: 'Clear plan',
      danger: true,
    })
    if (ok) await remove(sessionId)
  }

  return (
    <div data-testid="living-plan-panel" className="h-full overflow-y-auto p-4 md:p-6">
      <div className="max-w-3xl mx-auto space-y-4">
        {/* Header / controls */}
        <Card className="p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-0.5 min-w-0">
              <div className="flex items-center gap-2">
                <span className="eyebrow">Living Plan</span>
                <span
                  data-testid="plan-status-badge"
                  className={`border px-1.5 py-0.5 text-[10px] uppercase tracking-wide ${
                    prog.allDone
                      ? 'border-[var(--success)] text-[var(--success)]'
                      : plan.approved
                        ? 'border-[var(--accent)] text-[var(--accent)]'
                        : 'border-[var(--warn)] text-[var(--warn)]'
                  }`}
                >
                  {prog.allDone ? 'done' : running ? 'building' : plan.approved ? 'approved' : 'draft'}
                </span>
              </div>
              <div className="text-xs text-[var(--muted)]">
                Milestones {prog.milestonesDone}/{prog.milestonesTotal}
                {prog.tasksTotal > 0 ? ` · Tasks ${prog.tasksDone}/${prog.tasksTotal}` : ''}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {!editing && !prog.allDone && !running && (
                <Button variant="primary" disabled={starting} onClick={() => void handleStart()}>
                  {starting ? 'Starting…' : plan.approved ? 'Continue plan' : 'Approve & start'}
                </Button>
              )}
              {!editing ? (
                <Button variant="subtle" onClick={beginEdit}>Edit</Button>
              ) : (
                <>
                  <Button variant="primary" onClick={() => void saveEdit()}>Save</Button>
                  <Button variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
                </>
              )}
              {!editing && (
                <Button variant="ghost" onClick={() => void handleClear()}>Clear</Button>
              )}
            </div>
          </div>

          {/* Progress bar */}
          <div className="h-1.5 w-full bg-[var(--border)] overflow-hidden" aria-hidden="true">
            <div className="h-full bg-[var(--accent)]" style={{ width: `${pct}%` }} />
          </div>

          <label className="inline-flex items-center gap-2 text-xs text-[var(--muted)] cursor-pointer select-none">
            <input
              type="checkbox"
              className="w-3.5 h-3.5"
              checked={Boolean(plan.pause_between_milestones)}
              onChange={() => void togglePause(sessionId)}
            />
            Pause after each milestone so I can test before continuing
          </label>
        </Card>

        {/* Goal & out of scope */}
        <Card className="p-4 space-y-2">
          <div className="eyebrow">Goal</div>
          {editing ? (
            <textarea
              aria-label="Plan goal"
              rows={3}
              className={`${INPUT} w-full px-2 py-1.5 text-xs`}
              value={draftGoal}
              onChange={(e) => setDraftGoal(e.target.value)}
            />
          ) : (
            <p className="text-xs text-[var(--text)] leading-relaxed whitespace-pre-wrap">
              {plan.goal || 'No goal recorded.'}
            </p>
          )}
          {plan.out_of_scope.length > 0 && !editing && (
            <div className="pt-1 text-[11px] text-[var(--faint)]">
              <span className="uppercase tracking-wide">Out of scope:</span>{' '}
              {plan.out_of_scope.join(' · ')}
            </div>
          )}
        </Card>

        {/* Milestones */}
        <div className="space-y-3" data-testid="plan-milestones">
          {(editing ? draftMilestones : plan.milestones).map((m, mi) => (
            <div key={m.id} data-testid={`milestone-${m.id}`}>
            <Card className="p-4 space-y-2.5">
              <div className="flex items-start justify-between gap-2">
                <div className="flex-1 min-w-0 space-y-1">
                  {editing ? (
                    <div className="space-y-1.5">
                      <input
                        aria-label={`Milestone ${m.id} title`}
                        className={`${INPUT} w-full px-2 py-1 text-xs`}
                        value={m.title}
                        onChange={(e) => {
                          const v = e.target.value
                          setDraftMilestones((list) => list.map((x, i) => (i === mi ? { ...x, title: v } : x)))
                        }}
                      />
                      <input
                        aria-label={`Milestone ${m.id} verify`}
                        placeholder="How to verify this milestone…"
                        className={`${INPUT} w-full px-2 py-1 text-[11px]`}
                        value={m.verify}
                        onChange={(e) => {
                          const v = e.target.value
                          setDraftMilestones((list) => list.map((x, i) => (i === mi ? { ...x, verify: v } : x)))
                        }}
                      />
                    </div>
                  ) : (
                    <>
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="sys text-[11px] text-[var(--faint)]">{m.id}</span>
                        <span className="text-sm font-medium text-[var(--text)]">{m.title}</span>
                      </div>
                      {m.verify && (
                        <div className="text-[11px] text-[var(--muted)]">
                          <span className="text-[var(--faint)]">Verify:</span> {m.verify}
                        </div>
                      )}
                    </>
                  )}
                </div>
                <span className={`shrink-0 border px-1.5 py-0.5 text-[10px] uppercase tracking-wide ${STATUS_STYLE[m.status] ?? STATUS_STYLE.todo}`}>
                  {m.status.replace('_', ' ')}
                </span>
              </div>

              {m.tasks.length > 0 ? (
                <ul className="space-y-1.5 pt-1 border-t border-[var(--border)]">
                  {m.tasks.map((t) => (
                    <li key={t.id} data-testid={`task-${t.id}`} className="flex items-start gap-2 text-xs">
                      <input
                        type="checkbox"
                        aria-label={`Toggle task ${t.title}`}
                        className="mt-0.5 w-3.5 h-3.5 shrink-0"
                        checked={t.status === 'done'}
                        disabled={editing}
                        onChange={() => void toggleTask(sessionId, m.id, t.id)}
                      />
                      <div className="min-w-0 flex-1">
                        <span
                          className={
                            t.status === 'done'
                              ? 'line-through text-[var(--faint)]'
                              : t.status === 'in_progress'
                                ? 'text-[var(--accent)] font-medium'
                                : t.status === 'skipped'
                                  ? 'line-through text-[var(--faint)]'
                                  : 'text-[var(--text)]'
                          }
                        >
                          {t.title}
                        </span>
                        {t.status === 'in_progress' && (
                          <span className="ml-1.5 text-[10px] text-[var(--accent)]">in progress</span>
                        )}
                        {t.notes && (
                          <p className="text-[11px] text-[var(--faint)] mt-0.5">{t.notes}</p>
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
              ) : (
                m.status !== 'done' && (
                  <p className="text-[11px] text-[var(--faint)] italic pt-1 border-t border-[var(--border)]">
                    Tasks will be planned from real code once the previous milestone lands.
                  </p>
                )
              )}
            </Card>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
