import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, type FsDirEntry } from '../lib/api'
import { Icon } from './Icon'
import { Button, Input } from './ui'

type Crumb = { label: string; path: string }

function buildCrumbs(fullPath: string): Crumb[] {
  if (!fullPath) return []
  // Handle POSIX paths (/a/b/c) and Windows drive paths (C:\a\b).
  const winDrive = fullPath.match(/^([A-Za-z]:)[\\/]/)
  if (winDrive) {
    const drive = winDrive[1]
    const rest = fullPath.slice(drive.length).replace(/^[\\/]+/, '')
    const parts = rest ? rest.split(/[\\/]+/).filter(Boolean) : []
    const crumbs: Crumb[] = [{ label: `${drive}\\`, path: `${drive}\\` }]
    let acc = `${drive}\\`
    for (const part of parts) {
      acc = acc.endsWith('\\') ? `${acc}${part}` : `${acc}\\${part}`
      crumbs.push({ label: part, path: acc })
    }
    return crumbs
  }
  const parts = fullPath.split('/').filter(Boolean)
  const crumbs: Crumb[] = [{ label: '/', path: '/' }]
  let acc = ''
  for (const part of parts) {
    acc += `/${part}`
    crumbs.push({ label: part, path: acc })
  }
  return crumbs
}

/**
 * In-app folder picker backed by the Glyph server's filesystem endpoints. Used when the native
 * desktop folder picker is unavailable (plain browser or remote server connection), so the user
 * can still browse folders and create a new folder without typing a full path by hand.
 */
export function FolderPickerDialog({
  initialPath = '',
  onSelect,
  onClose,
}: {
  initialPath?: string
  onSelect: (path: string) => void
  onClose: () => void
}) {
  const [currentPath, setCurrentPath] = useState('')
  const [parentPath, setParentPath] = useState<string | null>(null)
  const [homePath, setHomePath] = useState('')
  const [dirs, setDirs] = useState<FsDirEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [showHidden, setShowHidden] = useState(false)

  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState('')
  const [createError, setCreateError] = useState('')
  const [createBusy, setCreateBusy] = useState(false)

  const reqId = useRef(0)

  const load = useCallback(async (targetPath: string, opts?: { hidden?: boolean; fallback?: boolean }) => {
    const id = ++reqId.current
    setLoading(true)
    setError('')
    try {
      const res = await api.listFsDirs(targetPath, {
        showHidden: opts?.hidden ?? showHidden,
        fallback: opts?.fallback,
      })
      if (id !== reqId.current) return
      setCurrentPath(res.path)
      setParentPath(res.parent)
      setHomePath(res.home)
      setDirs(res.dirs)
    } catch (e) {
      if (id !== reqId.current) return
      setError(e instanceof Error ? e.message : 'Could not open folder')
    } finally {
      if (id === reqId.current) setLoading(false)
    }
  }, [showHidden])

  // Initial load: start at the typed path if it exists (or its nearest existing ancestor), else home.
  const initDone = useRef(false)
  useEffect(() => {
    if (initDone.current) return
    initDone.current = true
    void load(initialPath.trim(), { fallback: true })
  }, [initialPath, load])

  const crumbs = useMemo(() => buildCrumbs(currentPath), [currentPath])

  const toggleHidden = (next: boolean) => {
    setShowHidden(next)
    void load(currentPath, { hidden: next })
  }

  const openCreate = () => {
    setCreating(true)
    setNewName('')
    setCreateError('')
  }

  const cancelCreate = () => {
    setCreating(false)
    setNewName('')
    setCreateError('')
  }

  const submitCreate = async () => {
    const trimmed = newName.trim()
    if (!trimmed || !currentPath || createBusy) return
    setCreateBusy(true)
    setCreateError('')
    try {
      const res = await api.createFsDir(currentPath, trimmed)
      setCreating(false)
      setNewName('')
      await load(res.path)
    } catch (e) {
      setCreateError(e instanceof Error ? e.message : 'Could not create folder')
    } finally {
      setCreateBusy(false)
    }
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    e.stopPropagation()
    if (e.key === 'Escape') {
      e.preventDefault()
      if (creating) cancelCreate()
      else onClose()
      return
    }
    if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'k') {
      e.preventDefault()
      onClose()
    }
  }

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/60"
      onClick={(e) => { e.stopPropagation(); onClose() }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Choose folder"
        className="g-glitch-in flex w-[min(520px,92vw)] flex-col border border-[var(--border-soft)] bg-[var(--panel)] p-4"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={onKeyDown}
        onKeyUp={(e) => e.stopPropagation()}
      >
        <div className="mb-3 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-[15px] font-bold text-[var(--text)]">
            <Icon name="project" size={14} className="text-[var(--accent)]" />
            <span>Choose folder</span>
          </div>
          <div className="flex items-center gap-1.5">
            {homePath && currentPath !== homePath && (
              <Button variant="subtle" size="sm" onClick={() => void load(homePath)} title="Go to home folder">
                Home
              </Button>
            )}
            <Button
              variant="subtle"
              size="sm"
              disabled={!parentPath || loading}
              onClick={() => parentPath && void load(parentPath)}
              title="Go up one folder"
            >
              Up
            </Button>
            <Button
              variant="subtle"
              size="sm"
              disabled={!currentPath || creating}
              onClick={openCreate}
              title="Create a new folder here"
            >
              <Icon name="folder-plus" size={13} /> New folder
            </Button>
          </div>
        </div>

        {/* Clickable path breadcrumbs */}
        <nav
          aria-label="Current path"
          className="mb-2 flex items-center gap-1 overflow-x-auto whitespace-nowrap border border-[var(--border)] bg-[var(--bg)] px-2 py-1 text-[11px] text-[var(--muted)]"
        >
          {crumbs.length > 0 ? crumbs.map((c, i) => (
            <span key={c.path} className="flex items-center gap-1">
              {i > 0 && <span className="text-[var(--faint)]" aria-hidden="true">/</span>}
              <button
                type="button"
                className={`g-press hover:text-[var(--text)] ${
                  i === crumbs.length - 1 ? 'font-medium text-[var(--text)]' : ''
                }`}
                onClick={() => void load(c.path)}
              >
                {c.label}
              </button>
            </span>
          )) : (
            <span className="text-[var(--faint)]">{loading ? 'Loading…' : '—'}</span>
          )}
        </nav>

        {/* Inline new-folder form */}
        {creating && (
          <div className="mb-2 space-y-1.5 border border-[var(--border-soft)] bg-[var(--bg)] p-2">
            <div className="flex items-center gap-1.5">
              <Input
                aria-label="New folder name"
                autoFocus
                placeholder="New folder name…"
                disabled={createBusy}
                value={newName}
                onChange={(e) => { setNewName(e.target.value); if (createError) setCreateError('') }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    e.stopPropagation()
                    void submitCreate()
                  }
                }}
              />
              <Button variant="primary" size="sm" disabled={createBusy || !newName.trim()} onClick={() => void submitCreate()}>
                Create
              </Button>
              <Button variant="subtle" size="sm" disabled={createBusy} onClick={cancelCreate}>
                Cancel
              </Button>
            </div>
            {createError && <div className="text-[11px] text-[var(--danger)]">{createError}</div>}
          </div>
        )}

        {/* Subfolders list */}
        <div className="h-[260px] overflow-y-auto border border-[var(--border)] bg-[var(--bg)]">
          {error ? (
            <div className="p-3 text-xs text-[var(--danger)]">{error}</div>
          ) : loading && dirs.length === 0 ? (
            <div className="p-3 text-xs text-[var(--muted)]">Loading…</div>
          ) : dirs.length === 0 ? (
            <div className="p-3 text-xs text-[var(--faint)]">No subfolders here.</div>
          ) : (
            <ul aria-label="Subfolders">
              {dirs.map((d) => (
                <li key={d.path}>
                  <button
                    type="button"
                    className="g-row flex w-full items-center gap-2 px-2.5 py-1.5 text-left text-xs text-[var(--text)] hover:bg-[var(--accent-soft)]"
                    onClick={() => void load(d.path)}
                  >
                    <Icon name="project" size={13} className="text-[var(--accent)]" />
                    <span className="truncate">{d.name}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* Footer */}
        <div className="mt-3 flex items-center justify-between gap-2">
          <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-[var(--muted)]">
            <input
              type="checkbox"
              checked={showHidden}
              onChange={(e) => toggleHidden(e.target.checked)}
            />
            <span>Show hidden</span>
          </label>
          <div className="flex items-center gap-2">
            <Button variant="subtle" onClick={onClose}>Cancel</Button>
            <Button
              variant="primary"
              disabled={!currentPath || loading}
              onClick={() => currentPath && onSelect(currentPath)}
            >
              Choose this folder
            </Button>
          </div>
        </div>
      </div>
    </div>
  )
}
