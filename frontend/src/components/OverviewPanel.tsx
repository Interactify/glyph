import { useEffect } from 'react'
import { useOverview } from '../store/overview'
import { DeskStatus } from './DeskStatus'
import { EmptyState } from './EmptyState'
import { StatusGlyph } from './StatusGlyph'
import { NEEDS_YOU_MARK, STATUS_GLYPH } from '../lib/status'
import { Button, CARD, PanelHeader, SectionHeader } from './ui'
import { NO_PROJECT_ID } from '../lib/api'
import { RowMenu } from './RowMenu'
import { askDeleteProject } from '../store/projects'
import { useToasts } from '../store/toasts'
import type { ProjectTab } from './ProjectPanel'

/** Delete, after the one confirmation every route to it asks; a refusal (a starting autopilot
 *  shift: 409) is said, not swallowed. */
const deleteProject = (pid: string) => {
  askDeleteProject(pid).catch((e) =>
    useToasts.getState().push(e instanceof Error ? e.message : 'Could not delete the project', 'error'))
}

/** Every project at a glance: what runs, what waits in the queue, and — since several projects run
 *  at once (C4) — which sessions wait on YOU, each a way straight into that session. */
export function OverviewPanel({ onOpenSession, onOpenProject }: {
  onOpenSession?: (pid: string, sid: string) => void
  /** The project's page, from its name: the way in for a project with no open chat in the sidebar. */
  onOpenProject?: (pid: string, tab?: ProjectTab) => void
} = {}) {
  const { projects, paused } = useOverview()
  useEffect(() => { useOverview.getState().load() }, [])
  return (
    <main className="flex-1 overflow-y-auto">
      <PanelHeader title="Overview">
        <span className="sys text-[11px] text-[var(--faint)]">{paused ? '‖ queue paused' : '▶ running'}</span>
      </PanelHeader>
      <div className="p-3 sm:p-4">
        {projects.length === 0 && (
          <EmptyState title="No projects yet"
            hint="Create a project in the sidebar to group your sessions and tasks in one place." />
        )}
        <div className="space-y-3 max-w-3xl">
          {projects.map((p) => {
            const isRealProject = p.id !== NO_PROJECT_ID
            return (
              <section key={p.id} className={`${CARD} p-3 sm:p-4`}>
                {/* Wrap rather than squeeze: on a phone the project name, management action and row
                    menu each remain a normal, focusable control instead of hiding behind hover. */}
                <div className="flex flex-wrap items-center gap-2">
                  <SectionHeader as="h2" className="text-[var(--muted)] min-w-0 break-words">
                    {/* The hidden No-project project has no page. `uppercase` because the button
                        would otherwise drop the eyebrow's text-transform (preflight resets it). */}
                    {p.id === NO_PROJECT_ID || !onOpenProject ? p.name : (
                      <button type="button" className="uppercase tracking-[inherit] text-left break-words hover:text-[var(--accent)]"
                              title="Open the project (parts, dev env, settings)" onClick={() => onOpenProject(p.id)}>
                        {p.name}
                      </button>
                    )}
                  </SectionHeader>
                  {isRealProject && onOpenProject && (
                    <Button type="button" variant="subtle" onClick={() => onOpenProject(p.id)}>
                      Manage project
                    </Button>
                  )}
                  {/* The visible way to delete a project (⌘K has no button on a phone). Never on the
                      hidden No-project card: the server refuses it, and it holds every such chat. */}
                  {isRealProject && (
                    <RowMenu label="Project actions" actions={[
                      { key: 'delete-project', label: 'Delete project…', icon: 'delete', danger: true,
                        onSelect: () => deleteProject(p.id) },
                    ]} />
                  )}
                </div>
                {isRealProject && (
                  <dl data-project-metadata="" className="mt-2 flex flex-wrap items-start gap-x-3 gap-y-1 text-[11px] leading-relaxed text-[var(--faint)]">
                    <div className="flex min-w-0 max-w-full items-baseline gap-1">
                      <dt className="shrink-0">Folder</dt>
                      <dd className="min-w-0 break-all font-mono text-[var(--muted)]">{p.root_dir || 'not set'}</dd>
                    </div>
                    <div className="flex items-baseline gap-1">
                      <dt className="sr-only">Sessions</dt>
                      <dd className="tabular-nums text-[var(--muted)]">{p.session_count ?? 0} {(p.session_count ?? 0) === 1 ? 'session' : 'sessions'}</dd>
                    </div>
                    <div className="flex items-baseline gap-1">
                      <dt className="sr-only">Parts</dt>
                      <dd className="tabular-nums text-[var(--muted)]">{p.part_count ?? 0} {(p.part_count ?? 0) === 1 ? 'part' : 'parts'}</dd>
                    </div>
                  </dl>
                )}
                <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="sys text-[11px] text-[var(--faint)]">
                    {p.running.length ? `${p.running.length} running` : 'nothing running'}{p.queued ? ` · ${p.queued} queued` : ''}
                  </span>
                </div>
                {(p.needs_you?.length ?? 0) > 0 && (
                  <div className="space-y-0.5 mb-1.5">
                    {p.needs_you!.map((w) => (
                      <button key={w.session_id} type="button" data-needs-you=""
                              className="g-row flex items-center gap-2 text-xs w-full text-left hover:bg-[var(--border)]"
                              onClick={() => onOpenSession?.(p.id, w.session_id)}>
                        <StatusGlyph mark={NEEDS_YOU_MARK} />
                        <span className="truncate text-[var(--text)]">{w.title || 'Session'}</span>
                        <span className="sys ml-auto text-[11px] text-[var(--warn)] tabular-nums">
                          {w.count} {w.count === 1 ? 'prompt waits' : 'prompts wait'} for you
                        </span>
                      </button>
                    ))}
                  </div>
                )}
                {p.running.length > 0 && (
                  <div className="space-y-0.5">
                    {p.running.map((r) => (
                      <button key={r.session_id} type="button"
                              className="g-row flex items-center gap-2 text-xs w-full text-left hover:bg-[var(--border)]"
                              onClick={() => onOpenSession?.(p.id, r.session_id)}>
                        <StatusGlyph mark={STATUS_GLYPH.running} />
                        <span className="truncate text-[var(--text)]">{r.title}</span>
                      </button>
                    ))}
                  </div>
                )}
                {/* What the issue desk saw and does here — nothing when none of its repositories is on it. */}
                {isRealProject && (
                  <DeskStatus projectId={p.id} onOpenSession={onOpenSession} className="mt-2"
                              onOpenDesk={onOpenProject ? () => onOpenProject(p.id, 'desk') : undefined} />
                )}
              </section>
            )
          })}
        </div>
      </div>
    </main>
  )
}
