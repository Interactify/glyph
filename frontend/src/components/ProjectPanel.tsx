import { useState, useEffect, type ReactNode } from 'react'
import { Icon } from './Icon'
import type { IconName } from './Icon'
import { SectionHeader, Input, Field, Select, CARD } from './ui'
import { Button } from './ui/Button'
import { KnowledgePanel } from './KnowledgePanel'
import { PartsPanel } from './PartsPanel'
import { DeskPanel } from './DeskPanel'
import { ResetProjectCard } from './ResetProjectCard'
import { TabMenu } from './TabMenu'
import { useProjects } from '../store/projects'
import { useKnowledge } from '../store/knowledge'
import { useToasts } from '../store/toasts'
import { effortLevelsFor } from '../lib/effort'
import { effortsForModel, useChatModels } from '../lib/sessionModel'
import { useSettings } from '../store/settings'
import { lazyPanel } from './LazyPanel'

// A chunk of its own (redesign A3 Task 2), loaded the first time it is opened.
const DevEnvPanel = lazyPanel(() => import('./DevEnvPanel').then((m) => m.DevEnvPanel))

export type ProjectTab = 'parts' | 'desk' | 'devenv' | 'settings'
// Listed in the order the view menu shows them. Three since 2026-11-28: Improve, Components,
// Integrations and the old Overview went with the autopilot they served (see
// docs/superpowers/specs/2026-11-28-project-page-cleanup-design.md). The palette reads this list
// too, via commands.test.ts, so a tab added here has to be added there as well.
export const PROJECT_TABS: { id: ProjectTab; label: string; icon: IconName; group: string }[] = [
  { id: 'parts', label: 'Parts', icon: 'project', group: 'Project' },
  { id: 'desk', label: 'Issue desk', icon: 'list', group: 'Project' },
  { id: 'devenv', label: 'Dev env', icon: 'terminal', group: 'Project' },
  { id: 'settings', label: 'Settings', icon: 'settings', group: 'Setup' },
]

// One place for everything scoped to a project — opened by clicking the project name in the
// sidebar. It opens on Parts; Settings holds what is set once per project.
export function ProjectPanel({ projectId, projectName, tab: tabProp, onTabChange, onOpenSession }: {
  projectId: string | null
  projectName: string
  onOpenSession?: (projectId: string, sessionId: string) => void
  // The command palette lands on a TAB, not just on this panel, so the open tab can be steered from
  // outside. Both optional: left off, the panel owns its own tab exactly as it did before.
  tab?: ProjectTab
  onTabChange?: (t: ProjectTab) => void
}) {
  const project = useProjects((s) => s.projects.find((p) => p.id === projectId))
  const chatListing = useChatModels((s) => s.listing)
  const mainModelSetting = useSettings((s) => s.settings.model)
  const effortOptionsSetting = useSettings((s) => s.settings.effort_options)
  const listedMainEfforts = effortsForModel(chatListing, mainModelSetting || chatListing?.follow?.ref)
  const projectEffortOptions = effortLevelsFor(
    listedMainEfforts.length ? listedMainEfforts : effortOptionsSetting,
    project?.reasoning_effort,
  )
  const [ownTab, setOwnTab] = useState<ProjectTab>('parts')
  const tab = tabProp ?? ownTab
  const setTab = (t: ProjectTab) => { setOwnTab(t); onTabChange?.(t) }
  const [rootDir, setRootDir] = useState(project?.root_dir ?? '')
  useEffect(() => { setRootDir(project?.root_dir ?? '') }, [projectId, project?.root_dir])
  // Only this project's answer counts: until the Memory panel has loaded it, the switch reads on.
  const memoryKnown = useKnowledge((s) => s.projectId === projectId)
  const memoryOn = useKnowledge((s) => s.projectId !== projectId || s.memoryEnabled)

  const save = (dir: string) => {
    if (!projectId) return
    useProjects.getState().setRoot(projectId, dir)
    useToasts.getState().push('Project folder saved', 'success')
  }

  // Native folder picker — desktop app only. It returns a LOCAL absolute path, so it's hidden when
  // connected to a remote server (the project root is used server-side, where a local path is wrong)
  // and in a plain browser (no bridge). Same rule as the per-session picker in ConversationPane.
  const picker = (window as { glyph?: { pickFolder?: () => Promise<string> } }).glyph?.pickFolder
  const isRemote = (window as { glyph?: { connection?: { mode?: string } } }).glyph?.connection?.mode === 'remote'
  const canBrowse = Boolean(picker) && !isRemote && Boolean(projectId)
  const browse = async () => {
    if (!picker) return
    const dir = await picker()
    if (dir) { setRootDir(dir); save(dir) }  // picking a folder is a definite choice → save immediately
  }

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 min-h-0">
      <div className="px-4 py-2 flex items-center gap-2 border-b border-[var(--border)]">
        <Icon name="project" size={14} className="text-[var(--accent)]" />
        <span className="text-[15px] font-bold">{projectName || 'Project'}</span>
        <span className="eyebrow ml-1">project</span>
        {/* One slot, not eight. Until ⌘K existed this strip WAS the navigation and had to show
            every destination; now the palette reaches all of them (and the twenty panels outside
            this one), so what is left for the header is orientation — which view you are in — and
            a way to see what else is next to it. */}
        <div className="ml-auto flex items-center gap-1">
          <TabMenu tabs={PROJECT_TABS} current={tab} onSelect={setTab} />
        </div>
      </div>

      {tab === 'settings' && (
        <div className="p-4 space-y-8 max-w-3xl overflow-y-auto">
          <Section title="Project folder" hint="Absolute path to this project's code. New sessions use this folder.">
            <Field label="Root directory">
              <div className="flex gap-2">
                <Input
                  value={rootDir}
                  onChange={(e) => setRootDir(e.target.value)}
                  placeholder="/absolute/path/to/project"
                />
                {canBrowse && (
                  <Button variant="subtle" onClick={browse} title="Choose the folder with a native picker">
                    <Icon name="project" size={13} /> Browse…
                  </Button>
                )}
                <Button disabled={!projectId} onClick={() => save(rootDir)}>
                  Save
                </Button>
              </div>
            </Field>
            <Field label="Thinking depth" hint="How hard the model thinks on this project's tasks, unless a task says otherwise.">
              <Select
                className="py-1.5"
                value={project?.reasoning_effort ?? ''}
                onChange={(e) => projectId && useProjects.getState().setReasoningEffort(projectId, e.target.value)}
              >
                <option value="">(inherit from global)</option>
                {projectEffortOptions.map((l) => <option key={l} value={l}>{l}</option>)}
              </Select>
            </Field>
          </Section>

          <Section title="Memory & skills" hint="Everything the model has learned and remembers for this project — edit or delete facts/skills here.">
            <label className="flex items-start gap-2 mb-1 text-[13px]">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={memoryOn}
                disabled={!projectId || !memoryKnown}
                onChange={(e) => useKnowledge.getState().setMemoryEnabled(e.target.checked)}
              />
              <span>Use project memory</span>
            </label>
            <p className="mb-2 text-[11px] text-[var(--faint)]">
              Off: Glyph neither uses nor saves this project's remembered facts. They stay below and
              come back when you turn it on.
            </p>
            {!memoryOn && (
              <p className="mb-2 text-[12px] text-[var(--muted)]">Memory is off — these facts are not used.</p>
            )}
            <KnowledgePanel projectId={projectId} embedded tiers={['project']} />
          </Section>

          {/* Folded closed: it deletes what Glyph has learned, and is rarely what you came for. */}
          <details className={CARD}>
            <summary className="cursor-pointer px-3 py-2 text-[13px] font-bold">Start over</summary>
            <div className="px-3 pb-3">
              <p className="mb-2 text-[11px] text-[var(--faint)]">
                Delete what Glyph has learned about this project so a scan can start from scratch. Your
                repositories, your parts and the project itself are untouched.
              </p>
              <ResetProjectCard projectId={projectId} />
            </div>
          </details>
        </div>
      )}

      {tab === 'parts' && (
        <PartsPanel projectId={projectId} onOpenSession={onOpenSession} onOpenDesk={() => setTab('desk')} />
      )}
      {tab === 'desk' && <DeskPanel projectId={projectId} onOpenSession={onOpenSession} />}

      {tab === 'devenv' && <DevEnvPanel projectId={projectId} />}
    </main>
  )
}

function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section>
      <SectionHeader as="h2" className="mb-1">{title}</SectionHeader>
      {hint && <p className="mb-2 text-[11px] text-[var(--faint)]">{hint}</p>}
      {children}
    </section>
  )
}
