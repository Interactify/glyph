import { useEffect, useRef, useState } from 'react'
import { useParts } from '../store/parts'
import { Button, Card, Input, PanelHeader, SectionHeader } from './ui'
import { RowMenu, type RowAction } from './RowMenu'
import { Icon } from './Icon'
import { EmptyState } from './EmptyState'
import { FolderPickerDialog } from './FolderPickerDialog'
import { useToasts } from '../store/toasts'
import { confirmAction } from '../store/confirm'
import { OrientationCard } from './OrientationCard'
import { api, type LinkReposResult, type Part, type PartScanResult, type ScannedRepository } from '../lib/api'

/** The folder a path points at, for naming a part after the repository you picked. */
function folderName(path: string): string {
  return path.replace(/[/\\]+$/, '').split(/[/\\]/).pop() ?? ''
}

function normalizedName(name: string): string {
  return name.trim().toLowerCase()
}

type ScanRow = ScannedRepository & { originalName: string }
type ScanResult = Omit<PartScanResult, 'repositories'> & { repositories: ScanRow[] }

/** A conflict is not just a badge: an edited, unique name can resolve a scan-time conflict. */
function duplicateReason(
  repo: ScanRow,
  name: string,
  repositories: ScanRow[],
  parts: Part[],
): string {
  if (repo.already_part || parts.some((part) => part.root_dir === repo.path)) return 'Already part'
  const candidate = normalizedName(name)
  if (!candidate) return 'Name required'
  const existing = parts.some((part) => normalizedName(part.name) === candidate)
  const scanConflict = repositories.some((other) => other.path !== repo.path
    && normalizedName(other.name) === candidate)
  const unresolvedScanConflict = repo.name_conflict && normalizedName(repo.originalName) === candidate
  return existing || scanConflict || unresolvedScanConflict ? 'Name conflict' : ''
}

// A part is one REPOSITORY of a solution — its own git, its own components. The
// default part is what everything project-scoped still reads, so it is called out rather than hidden.
export function PartsPanel({ projectId, onOpenSession, onOpenDesk }: {
  projectId: string | null
  onOpenSession?: (projectId: string, sessionId: string) => void
  onOpenDesk?: () => void
}) {
  const { parts, selectedId, loading } = useParts()
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState('')
  const [dir, setDir] = useState('')
  const [linkResult, setLinkResult] = useState<LinkReposResult | null>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [scanResult, setScanResult] = useState<ScanResult | null>(null)
  const [scanning, setScanning] = useState(false)
  const [selectedPaths, setSelectedPaths] = useState<string[]>([])
  const [addingParts, setAddingParts] = useState(false)
  const [addErrors, setAddErrors] = useState<Record<string, string>>({})
  const scanRequest = useRef(0)
  const linkRequest = useRef(0)

  useEffect(() => {
    // A response from the previous project must not populate this project's Parts panel.
    scanRequest.current += 1
    linkRequest.current += 1
    setScanning(false)
    if (projectId) void useParts.getState().load(projectId)
    setScanResult(null)
    setSelectedPaths([])
    setAddErrors({})
    setLinkResult(null)
    setAdding(false)
    setName('')
    setDir('')
    setPickerOpen(false)
  }, [projectId])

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
    const request = ++linkRequest.current
    const res = await api.linkRepos(projectId)
    if (request !== linkRequest.current) return
    setLinkResult(res)
    if (!res.ok) { useToasts.getState().push(res.error || 'Could not link repositories', 'error'); return }
    if (Object.keys(res.linked).length > 0) await useParts.getState().load(projectId)
  }

  // The native bridge returns a path on this machine. A browser or a remote connection instead
  // browses through the server-backed dialog, so picking a folder never depends on a local bridge.
  const picker = (window as { glyph?: { pickFolder?: () => Promise<string> } }).glyph?.pickFolder
  const isRemote = (window as { glyph?: { connection?: { mode?: string } } })
    .glyph?.connection?.mode === 'remote'
  const useNativePicker = Boolean(picker) && !isRemote

  function applyPickedFolder(picked: string) {
    setDir(picked)
    // Name the part after the folder you picked — but never over something you already typed.
    setName((current) => current.trim() || folderName(picked))
    setPickerOpen(false)
  }

  async function browse() {
    if (!useNativePicker || !picker) { setPickerOpen(true); return }
    const picked = await picker()
    if (picked) applyPickedFolder(picked)
  }

  async function scan() {
    if (!projectId || scanning) return
    const request = ++scanRequest.current
    setScanning(true)
    setScanResult(null)
    setSelectedPaths([])
    setAddErrors({})
    try {
      const result = await api.scanParts(projectId)
      if (request !== scanRequest.current) return
      const repositories = (result.repositories ?? []).map((repo) => ({ ...repo, originalName: repo.name }))
      setScanResult({
        ...result,
        root_dir: result.root_dir ?? '',
        repositories,
        errors: result.errors ?? [],
      })
      setSelectedPaths(repositories
        .filter((repo) => !duplicateReason(repo, repo.name, repositories, parts)
          && !repo.nested
          && repo.ownership !== 'external'
          && repo.recommended !== false)
        .map((repo) => repo.path))
    } catch (error) {
      if (request !== scanRequest.current) return
      setScanResult({
        ok: false,
        error: error instanceof Error ? error.message : 'Could not scan project folders',
        root_dir: '', repositories: [], errors: [],
      })
    } finally {
      if (request === scanRequest.current) setScanning(false)
    }
  }

  function changeScannedName(repo: ScanRow, value: string) {
    if (!scanResult) return
    const repositories = scanResult.repositories.map((item) => item.path === repo.path
      ? { ...item, name: value } : item)
    setScanResult({ ...scanResult, repositories })
    setSelectedPaths((current) => current.filter((path) => {
      const candidate = repositories.find((item) => item.path === path)
      return candidate && !duplicateReason(candidate, candidate.name, repositories, parts)
    }))
    setAddErrors((current) => {
      const next = { ...current }
      delete next[repo.path]
      return next
    })
  }

  function toggleScanned(path: string, checked: boolean) {
    setSelectedPaths((current) => checked
      ? [...new Set([...current, path])]
      : current.filter((item) => item !== path))
  }

  async function addSelected() {
    if (!projectId || !scanResult || addingParts) return
    const repositories = scanResult.repositories.filter((repo) => selectedPaths.includes(repo.path)
      && !duplicateReason(repo, repo.name, scanResult.repositories, parts))
    if (repositories.length === 0) return
    setAddingParts(true)
    const failures: Record<string, string> = {}
    const added: string[] = []
    try {
      // There is deliberately no bulk backend write here: each existing addPart call remains the
      // source of truth, and a failure is reported against its own repository rather than hidden.
      for (const repo of repositories) {
        try {
          const result = await useParts.getState().add(projectId, {
            name: repo.name.trim(), root_dir: repo.path,
          })
          if (result.ok) added.push(repo.path)
          else failures[repo.path] = result.error || 'Could not add this repository'
        } catch (error) {
          failures[repo.path] = error instanceof Error ? error.message : 'Could not add this repository'
        }
      }
      setScanResult({
        ...scanResult,
        repositories: scanResult.repositories.map((repo) => added.includes(repo.path)
          ? { ...repo, already_part: true } : repo),
      })
      setSelectedPaths((current) => current.filter((path) => !added.includes(path)))
      setAddErrors(failures)
    } finally {
      // Reload even when some adds failed: successful rows and any server-side changes are visible.
      try {
        await useParts.getState().load(projectId)
      } catch (error) {
        useToasts.getState().push(error instanceof Error ? error.message : 'Could not reload parts', 'error')
      } finally {
        setAddingParts(false)
      }
    }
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

  const scannedRepositories = scanResult?.repositories ?? []
  const eligibleRepositories = scannedRepositories.filter((repo) =>
    !duplicateReason(repo, repo.name, scannedRepositories, parts))
  const eligibleSelected = eligibleRepositories.filter((repo) => selectedPaths.includes(repo.path))
  const linkRows: { name: string; label: string; slug?: string; className: string }[] = linkResult ? [
    ...Object.entries(linkResult.linked).map(([name, slug]) => ({
      name, slug, label: 'Linked', className: 'text-[var(--success)]',
    })),
    ...linkResult.already.map((name) => ({
      name, label: 'Already linked', className: 'text-[var(--muted)]',
    })),
    ...linkResult.no_remote.map((name) => ({
      name, label: 'No GitHub remote', className: 'text-[var(--faint)]',
    })),
    ...linkResult.missing.map((name) => ({
      name, label: 'Folder not found', className: 'text-[var(--warn)]',
    })),
  ] : []

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 min-h-0 overflow-y-auto">
      <PanelHeader title="Parts — one repository each, maintained on its own" className="flex-wrap">
        <div className="flex max-w-full flex-wrap items-center gap-2">
          <Button variant="subtle" onClick={scan} disabled={!projectId || scanning || addingParts}>
            {scanning ? 'Scanning…' : 'Scan project folders'}
          </Button>
          <Button variant="subtle" onClick={linkRepos} disabled={!projectId}
            title="Read each part's git remote and register the matching GitHub repository, in place">
            Link repositories
          </Button>
          {onOpenDesk && (
            <Button variant="subtle" onClick={onOpenDesk} disabled={!projectId}>
              Open Issue desk
            </Button>
          )}
          <Button onClick={() => setAdding(true)}>Add part</Button>
        </div>
      </PanelHeader>

      {scanning && (
        <Card className="mx-4 mt-3 p-3 text-xs text-[var(--muted)]">
          <span role="status">Scanning project folders…</span>
        </Card>
      )}

      {scanResult && (
        <Card className="mx-4 mt-3 p-3 space-y-2 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <SectionHeader as="span">Discovered repositories</SectionHeader>
            <Button variant="ghost" onClick={() => { setScanResult(null); setSelectedPaths([]); setAddErrors({}) }}>
              Dismiss
            </Button>
          </div>
          <div className="break-all text-[11px] text-[var(--muted)]">
            <span className="text-[var(--faint)]">Scanned root: </span>
            {scanResult.root_dir || 'No root directory'}
          </div>
          {!scanResult.ok && (
            <div role="alert" className="text-[var(--danger)]">
              {scanResult.error || 'Could not scan this project folder.'}
            </div>
          )}
          {scanResult.ok && scannedRepositories.length === 0 && (
            <div className="text-[var(--muted)]">No repositories found under this root.</div>
          )}
          {scanResult.errors.length > 0 && (
            <ul aria-label="Scan errors" className="space-y-1 text-[var(--danger)]">
              {scanResult.errors.map((error) => (
                <li key={`${error.path}-${error.message}`} className="break-all">
                  <span className="text-[var(--muted)]">{error.path}: </span>{error.message}
                </li>
              ))}
            </ul>
          )}
          {scannedRepositories.length > 0 && (
            <ul aria-label="Discovered repositories" className="space-y-2">
              {scannedRepositories.map((repo) => {
                const duplicate = duplicateReason(repo, repo.name, scannedRepositories, parts)
                const isAlreadyPart = repo.already_part || duplicate === 'Already part'
                const checked = selectedPaths.includes(repo.path) && !duplicate
                return (
                  <li key={repo.path} className="rounded-md border border-[var(--border-soft)] p-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <label className="flex min-w-0 items-center gap-2">
                        <input
                          type="checkbox"
                          aria-label={`Include ${repo.relative_path}`}
                          checked={checked}
                          disabled={addingParts || Boolean(duplicate)}
                          onChange={(event) => toggleScanned(repo.path, event.target.checked)}
                        />
                        <span className="break-all font-medium">{repo.relative_path}</span>
                      </label>
                      <Input
                        aria-label={`Name for ${repo.relative_path}`}
                        className="min-w-36 flex-1 sm:max-w-56"
                        value={repo.name}
                        disabled={addingParts || isAlreadyPart}
                        onChange={(event) => changeScannedName(repo, event.target.value)}
                      />
                      <div className="flex flex-wrap gap-1">
                        {isAlreadyPart && <span className="eyebrow">Already part</span>}
                        {duplicate === 'Name conflict' && <span className="eyebrow text-[var(--warn)]">Name conflict</span>}
                        {repo.ownership === 'external' && <span className="eyebrow text-[var(--warn)]">3rd-party</span>}
                        {repo.nested && <span className="eyebrow">Nested</span>}
                      </div>
                    </div>
                    {repo.remote_slug && (
                      <div className="mt-1 break-all font-mono text-[11px] text-[var(--faint)]">
                        {repo.remote_slug}
                      </div>
                    )}
                    {duplicate === 'Name required' && (
                      <div className="mt-1 text-[11px] text-[var(--warn)]">{duplicate}</div>
                    )}
                    {addErrors[repo.path] && (
                      <div role="alert" className="mt-1 break-all text-[var(--danger)]">
                        Could not add {repo.relative_path}: {addErrors[repo.path]}
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
          )}
          {scannedRepositories.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-soft)] pt-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] text-[var(--faint)]">
                  {eligibleSelected.length} selected
                </span>
                {eligibleRepositories.length > 0 && (
                  <>
                    <Button
                      variant="ghost"
                      disabled={addingParts || eligibleSelected.length === eligibleRepositories.length}
                      onClick={() => setSelectedPaths(eligibleRepositories.map((repo) => repo.path))}
                    >
                      Select all
                    </Button>
                    <Button
                      variant="ghost"
                      disabled={addingParts || eligibleSelected.length === 0}
                      onClick={() => setSelectedPaths([])}
                    >
                      Select none
                    </Button>
                  </>
                )}
              </div>
              <Button
                disabled={addingParts || eligibleSelected.length === 0}
                onClick={addSelected}
              >
                {addingParts ? 'Adding…' : 'Add selected'}
              </Button>
            </div>
          )}
        </Card>
      )}

      {linkResult && (
        <Card className="mx-4 mt-3 p-3 space-y-3 text-xs">
          <div className="flex items-center justify-between gap-2">
            <SectionHeader as="span">GitHub linking</SectionHeader>
            <Button variant="ghost" onClick={() => setLinkResult(null)}>Dismiss</Button>
          </div>
          {!linkResult.ok && <div className="text-[var(--danger)]">{linkResult.error || 'Could not link repositories.'}</div>}
          {linkResult.ok && (
            <div aria-label="GitHub linking summary" className="flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
              <span>Linked: {Object.keys(linkResult.linked).length}</span>
              <span>Already linked: {linkResult.already.length}</span>
              <span>No GitHub remote: {linkResult.no_remote.length}</span>
              <span>Folder not found: {linkResult.missing.length}</span>
            </div>
          )}
          {linkRows.length > 0 && (
            <>
              <p className="text-[11px] text-[var(--faint)]">
                Last link run only — these results do not change Issue desk modes.
              </p>
              <ul aria-label="Per-part linking status" className="space-y-2">
                {linkRows.map((row) => (
                  <li key={row.name} className="min-w-0 border-t border-[var(--border-soft)] pt-2 first:border-t-0 first:pt-0">
                    <div className="flex flex-col gap-1 sm:flex-row sm:items-start sm:justify-between">
                      <span className="min-w-0 break-words font-medium">{row.name}</span>
                      <span className={`shrink-0 ${row.className}`}>{row.label}</span>
                    </div>
                    {row.slug && <div className="mt-1 break-all text-[11px] text-[var(--muted)]">{row.slug}</div>}
                  </li>
                ))}
              </ul>
            </>
          )}
          {linkResult.ok && linkRows.length === 0 && (
            <div className="text-[var(--faint)]">No parts to check.</div>
          )}
        </Card>
      )}

      {adding && (
        <Card className="m-4 p-3 flex flex-col gap-2 sm:flex-row sm:items-center">
          <Input aria-label="Part name" placeholder="Name (e.g. backend)" value={name} onChange={(e) => setName(e.target.value)} />
          <Input aria-label="Part directory" placeholder="Directory (absolute)" value={dir} onChange={(e) => setDir(e.target.value)} />
          <Button variant="subtle" onClick={browse} title={useNativePicker ? 'Choose the folder with a native picker' : 'Browse server folders'}>
            <Icon name="project" size={13} /> Browse…
          </Button>
          <Button onClick={save}>Save</Button>
          <Button variant="secondary" onClick={() => setAdding(false)}>Cancel</Button>
        </Card>
      )}

      {!loading && parts.length === 0 && !adding && !scanResult && (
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

      {pickerOpen && (
        <FolderPickerDialog
          initialPath={dir}
          onSelect={applyPickedFolder}
          onClose={() => setPickerOpen(false)}
        />
      )}
    </main>
  )
}
