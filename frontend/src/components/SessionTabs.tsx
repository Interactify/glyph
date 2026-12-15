import { Icon, type IconName } from './Icon'
import { useSessions } from '../store/sessions'
import { useLivingPlan, livingPlanProgress } from '../store/livingPlan'
import { useSourceControl } from '../store/sourceControl'

export type SessionTab = 'chat' | 'plan' | 'changes'

const TABS: { id: SessionTab; label: string; icon: IconName }[] = [
  { id: 'chat', label: 'Chat', icon: 'session' },
  { id: 'plan', label: 'Plan', icon: 'list' },
  { id: 'changes', label: 'Changes', icon: 'branch' },
]

export function SessionTabs({ active, onSelect }: { active: SessionTab; onSelect: (t: SessionTab) => void }) {
  const sessionId = useSessions((s) => s.selectedId)
  const plan = useLivingPlan((s) => (sessionId ? s.bySession[sessionId] : null))
  const prog = livingPlanProgress(plan)
  // How many files the project's repositories have uncommitted — the count the status bar shows.
  const changed = useSourceControl((s) => s.repos.reduce((n, r) => n + r.files.length, 0))

  return (
    <div className="flex items-center gap-1 px-3 pt-2 border-b border-[var(--border-soft)] bg-[var(--bg)]">
      {TABS.map((t) => {
        const isPlan = t.id === 'plan'
        const planLabel = isPlan && prog.milestonesTotal > 0
          ? (prog.tasksTotal > 0 ? `Plan · ${prog.tasksDone}/${prog.tasksTotal}` : `Plan · ${prog.milestonesDone}/${prog.milestonesTotal}`)
          : t.label
        return (
          <button
            key={t.id}
            onClick={() => onSelect(t.id)}
            className={`g-press flex items-center gap-1.5 px-3 py-1.5 text-sm border-b-2 -mb-px ${
              active === t.id
                ? 'border-[var(--accent)] text-[var(--text)]'
                : 'border-transparent text-[var(--muted)] hover:text-[var(--text)]'
            }`}
          >
            <Icon name={t.icon} size={12} />
            {isPlan ? planLabel
              : t.id === 'changes' && changed > 0 ? `Changes · ${changed}` : t.label}
          </button>
        )
      })}
    </div>
  )
}
