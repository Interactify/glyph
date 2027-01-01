import { useCallback, useEffect, useState } from 'react'
import { api, type DeskSetup, type DeskView } from '../lib/api'
import { DESK_PAGE, useDeskPage } from '../store/deskPage'
import { useParts } from '../store/parts'
import { useProjects } from '../store/projects'
import { useRepos } from '../store/repos'
import { Card, PanelHeader, Pill, SectionHeader } from './ui'
import { Icon } from './Icon'
import { EmptyState } from './EmptyState'
import { DeskHistory } from './DeskHistory'
import { DeskStatus } from './DeskStatus'
import { DeskDeploy } from './DeskDeploy'
import { DeskTester, DeskWorker, PartDesk } from './PartDesk'

// The issue desk's own tab (30/11: Parts had become too full), in two pages. Work is what it does now and
// everything it has made, each step opening the run behind it. Settings is each part's autopilot, the
// models it works with, and the beta it deploys to and tests on.
export function DeskPanel({ projectId, onOpenSession }: {
  projectId: string | null; onOpenSession?: (projectId: string, sessionId: string) => void
}) {
  const { parts, loading } = useParts()
  useEffect(() => { if (projectId) useParts.getState().load(projectId) }, [projectId])
  // The desk's setting lives on each repository; the part rows read it from the repos list.
  useEffect(() => { void useRepos.getState().load() }, [projectId])
  const page = useDeskPage((s) => (projectId ? s.pages[projectId]?.page : undefined)) ?? DESK_PAGE.page
  const [setup, setSetup] = useState<Record<string, DeskSetup['state'] | undefined>>({})
  const seen = useCallback((v: DeskView) => setSetup(Object.fromEntries(v.repos.map((r) => [r.slug, r.setup?.state]))), [])
  if (!projectId) return null
  const turnTo = (to: 'work' | 'settings') => useDeskPage.getState().set(projectId, { page: to })
  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 min-h-0 overflow-y-auto">
      <PanelHeader title="Issue desk — Glyph works this project's GitHub issues">
        <Pill active={page === 'work'} onClick={() => turnTo('work')}>Work</Pill>
        <Pill active={page === 'settings'} onClick={() => turnTo('settings')}>Settings</Pill>
      </PanelHeader>
      {page === 'work' ? (
        <div className="p-4 flex flex-col gap-5 max-w-4xl">
          <DeskStatus projectId={projectId} onOpenSession={onOpenSession} onView={seen} issues={false} />
          <DeskHistory projectId={projectId} onOpenSession={onOpenSession} setup={setup}
                       onSettings={() => turnTo('settings')} />
        </div>
      ) : (
      <div className="p-4 flex flex-col gap-5 max-w-4xl">
        <section className="space-y-2">
          <SectionHeader as="h2">Parts on the desk</SectionHeader>
          {!loading && parts.length === 0 && (
            <EmptyState title="No parts yet" hint="Add the project's repositories under Parts first." />
          )}
          {parts.map((p) => (
            <Card key={p.id} className="p-3 flex items-start justify-between gap-4">
              <div className="min-w-0">
                <div className="font-medium">{p.name}</div>
                {p.repo_slug && (
                  <div className="flex items-center gap-1 text-[10px] text-[var(--faint)]">
                    <Icon name="branch" size={11} /> {p.repo_slug}
                  </div>
                )}
              </div>
              <PartDesk projectId={projectId} part={p} />
            </Card>
          ))}
        </section>

        <section className="space-y-2">
          <SectionHeader as="h2">Dev environment</SectionHeader>
          <DeskContainers projectId={projectId} />
        </section>

        <section className="space-y-2">
          <SectionHeader as="h2">Models</SectionHeader>
          <div className="flex items-center gap-4 flex-wrap">
            <DeskWorker projectId={projectId} />
            <DeskTester projectId={projectId} />
          </div>
        </section>

        <section className="space-y-2">
          <SectionHeader as="h2">Beta</SectionHeader>
          <DeskDeploy projectId={projectId} onOpenSession={onOpenSession} />
        </section>
      </div>
      )}
    </main>
  )
}

// Whether the desk may start this project's stopped containers (30/11: asked here, never in an issue).
function DeskContainers({ projectId }: { projectId: string }) {
  const on = useProjects((s) => !!s.projects.find((p) => p.id === projectId)?.desk_start_containers)
  async function set(allowed: boolean) {
    await api.setDeskContainers(projectId, allowed)
    useProjects.setState((s) => ({
      projects: s.projects.map((p) => (p.id === projectId ? { ...p, desk_start_containers: allowed } : p)),
    }))
  }
  return (
    <div>
      <label className="flex items-start gap-2 text-[13px]">
        <input type="checkbox" className="mt-0.5" checked={on} onChange={(e) => void set(e.target.checked)} />
        <span>Start this project's containers when the desk needs them</span>
      </label>
      <p className="mt-1 text-[11px] text-[var(--faint)]">
        Glyph runs <code>docker compose up</code> in your own checkout for a run, and afterwards stops only the
        containers it started. Containers that already run are used as they are. Off: a stopped container
        stays stopped, and the run goes without it.
      </p>
    </div>
  )
}
