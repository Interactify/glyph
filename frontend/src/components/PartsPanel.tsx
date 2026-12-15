import { useEffect, useState } from 'react'
import { useParts } from '../store/parts'
import { Button, Card, Input, PanelHeader, SectionHeader } from './ui'
import { RowMenu, type RowAction } from './RowMenu'
import { Icon } from './Icon'
import { EmptyState } from './EmptyState'
import { useToasts } from '../store/toasts'
import { confirmAction } from '../store/confirm'
import { OrientationCard } from './OrientationCard'
import { api, type LinkReposResult, type Part } from '../lib/api'

/** The folder a path points at, for naming a part after the repository you picked. */
function folderName(path: string): string {
  return path.replace(/[/\\]+$/, '').split(/[/\\]/).pop() ?? ''
}

// A part is one REPOSITORY of a solution — its own git, its own components. The
// default part is what everything project-scoped still reads, so it is called out rather than hidden.
export function PartsPanel({ projectId, onOpenSession }: {
  projectId: string | null; onOpenSession?: (projectId: string, sessionId: string) => void
}) {
  const { parts, selectedId, loading } = useParts()
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState('')
  const [dir, setDir] = useState('')
  const [linkResult, setLinkResult] = useState<LinkReposResult | null>(null)

  useEffect(() => { if (projectId) useParts.getState().load(projectId) }, [projectId])

  async function save() {
    if (!projectId) return
    const res = await useParts.getState().add(projectId, { name: name.trim(), root_dir: dir.trim() })
    if (!res.ok) { useToasts.getState().push(res.error || 'Could not add the part', 'error'); return }
    setAdding(false); setName(''); setDir('')
  }

  // Each part's folder already knows its own git remote — nothing typed. Register it pointing at
  // that same folder, no clone. `no_remote` (no GitHub remote to find) is an ordinary outcome, not a
  // failure — a part must never quietly vanish from the report just because it didn't link.
  async function linkRepos() {
    if (!projectId) return
    const res = await api.linkRepos(projectId)
    setLinkResult(res)
    if (!res.ok) { useToasts.getState().push(res.error || 'Could not link repositories', 'error'); return }
    if (Object.keys(res.linked).length > 0) await useParts.getState().load(projectId)
  }

  // Native folder picker — desktop app only. It returns a LOCAL absolute path, so it is hidden when
  // connected to a remote server (the part's root is resolved server-side, where a local path is
  // wrong) and in a plain browser (no bridge). Same rule as the project root picker in ProjectPanel.
  const picker = (window as { glyph?: { pickFolder?: () => Promise<string> } }).glyph?.pickFolder
  const isRemote = (window as { glyph?: { connection?: { mode?: string } } })
    .glyph?.connection?.mode === 'remote'
  const canBrowse = Boolean(picker) && !isRemote

  async function browse() {
    if (!picker) return
    const picked = await picker()
    if (!picked) return
    setDir(picked)
    // Name the part after the folder you picked — but never over something you already typed.
    setName((current) => current.trim() || folderName(picked))
  }

  async function remove(p: Part) {
    if (!projectId) return
    const ok = await confirmAction({
      title: `Remove "${p.name}" from this solution?`,
      body: 'The repository stays exactly where it is — only Glyph stops treating it as part of this project.',
      confirmLabel: 'Remove', danger: true,
    })
    if (ok) await useParts.getState().remove(projectId, p.id)
  }

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 min-h-0 overflow-y-auto">
      <PanelHeader title="Parts — one repository each, maintained on its own">
        <Button variant="subtle" onClick={linkRepos} disabled={!projectId}
          title="Read each part's git remote and register the matching GitHub repository, in place">
          Link repositories
        </Button>
        <Button onClick={() => setAdding(true)}>Add part</Button>
      </PanelHeader>

      {linkResult && (
        <Card className="mx-4 mt-3 p-3 space-y-1.5 text-xs">
          <div className="flex items-center justify-between">
            <SectionHeader as="span">GitHub linking</SectionHeader>
            <Button variant="ghost" onClick={() => setLinkResult(null)}>Dismiss</Button>
          </div>
          {!linkResult.ok && <div className="text-[var(--danger)]">{linkResult.error || 'Could not link repositories.'}</div>}
          {Object.keys(linkResult.linked).length > 0 && (
            <div>
              <span className="text-[var(--success)]">Linked — </span>
              {Object.entries(linkResult.linked).map(([n, slug]) => `${n} → ${slug}`).join(', ')}
            </div>
          )}
          {linkResult.already.length > 0 && (
            <div><span className="text-[var(--muted)]">Already linked — </span>{linkResult.already.join(', ')}</div>
          )}
          {linkResult.no_remote.length > 0 && (
            <div>
              <span className="text-[var(--faint)]">No GitHub remote — </span>{linkResult.no_remote.join(', ')}
            </div>
          )}
          {linkResult.missing.length > 0 && (
            <div><span className="text-[var(--warn)]">Folder not found — </span>{linkResult.missing.join(', ')}</div>
          )}
          {linkResult.ok && !Object.keys(linkResult.linked).length && !linkResult.already.length
            && !linkResult.no_remote.length && !linkResult.missing.length && (
            <div className="text-[var(--faint)]">No parts to check.</div>
          )}
        </Card>
      )}

      {adding && (
        <Card className="m-4 p-3 flex gap-2 items-center">
          <Input placeholder="Name (e.g. backend)" value={name} onChange={(e) => setName(e.target.value)} />
          <Input placeholder="Directory (absolute)" value={dir} onChange={(e) => setDir(e.target.value)} />
          {canBrowse && (
            <Button variant="subtle" onClick={browse} title="Choose the folder with a native picker">
              <Icon name="project" size={13} /> Browse…
            </Button>
          )}
          <Button onClick={save}>Save</Button>
          <Button variant="secondary" onClick={() => setAdding(false)}>Cancel</Button>
        </Card>
      )}

      {!loading && parts.length === 0 && !adding && (
        <EmptyState title="No parts yet"
          hint="A solution is several repositories that must change together — a website, a backend, the services around it. Add one per repository." />
      )}

      <div className="p-4 flex flex-col gap-4">
        {parts.map((p) => (
          <div key={p.id} className="space-y-2">
            <Card selected={p.id === selectedId} className="p-3 flex items-center justify-between">
              <button className="text-left" onClick={() => useParts.getState().select(p.id)}>
                <div className="flex items-center gap-2">
                  <span className="font-medium">{p.name}</span>
                  {!!p.is_default && (
                    <span className="eyebrow">default</span>
                  )}
                </div>
                <div className="text-xs text-[var(--faint)]">{p.root_dir}</div>
                {p.repo_slug && (
                  <div className="flex items-center gap-1 text-[10px] text-[var(--faint)]">
                    <Icon name="branch" size={11} /> {p.repo_slug}
                  </div>
                )}
              </button>
              {/* Promoting and removing a part are its housekeeping: the row's menu (redesign A2 Task 5). */}
              <RowMenu label="Part actions" actions={[
                ...(!p.is_default && projectId ? [{ key: 'make-default', label: 'Make default', icon: 'check' as const,
                  onSelect: () => { void useParts.getState().makeDefault(projectId, p.id) } }] : []),
                { key: 'remove', label: 'Remove', icon: 'delete', danger: true, onSelect: () => { void remove(p) } },
              ] satisfies RowAction[]} />
            </Card>
            {projectId && <OrientationCard projectId={projectId} partId={p.id} />}
          </div>
        ))}
      </div>
    </main>
  )
}
