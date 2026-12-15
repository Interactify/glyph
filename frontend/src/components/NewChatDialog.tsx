import { useEffect, useMemo, useState } from 'react'
import { api, NO_PROJECT_ID, type Project } from '../lib/api'
import { useNewChat } from '../store/newChat'
import { useProjects } from '../store/projects'
import { useOpenChats } from '../store/openChats'
import { useParts } from '../store/parts'
import { useToasts } from '../store/toasts'
import { Button, Field, Input } from './ui'
import { Icon } from './Icon'
import { FolderPickerDialog } from './FolderPickerDialog'

const NEW_PROJECT = '__new__'
type Row = { id: string; label: string }

/** The folder a path points at, for naming a new project after the folder you picked. */
function folderName(path: string): string {
  return path.replace(/[/\\]+$/, '').split(/[/\\]/).pop() ?? ''
}

/**
 * One app-wide "New chat" picker: No project, a project, or a brand-new project. Mounted once in
 * App and driven by the newChat store, so the sidebar icon and ⌘K open the same dialog. The
 * server broadcasts `open_chat_added` for the created session, so nothing is added to the store
 * here. Add project (no chat) lands on the new project's page through `onOpenProject`: selecting it
 * alone left an empty chat view, which read as nothing having happened.
 */
export function NewChatDialog({ onOpenSession, onOpenProject }: {
  onOpenSession: (pid: string, sid: string) => void
  onOpenProject: (pid: string) => void
}) {
  const { isOpen, mode, close } = useNewChat()
  const projects = useProjects((s) => s.projects)
  const chats = useOpenChats((s) => s.chats)
  const [query, setQuery] = useState('')
  const [index, setIndex] = useState(0)
  const [form, setForm] = useState(false)
  const [name, setName] = useState('')
  const [folder, setFolder] = useState('')
  const [busy, setBusy] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  // The project the form already made: a retry after a failed chat must not make it twice.
  const [created, setCreated] = useState<Project | null>(null)

  useEffect(() => {
    if (!isOpen) return
    setQuery(''); setIndex(0); setName(''); setFolder(''); setBusy(false); setPickerOpen(false); setCreated(null)
    setForm(mode === 'new-project-only')
  }, [isOpen, mode])

  const rows = useMemo<Row[]>(() => {
    const latest = new Map<string, string>()
    for (const c of chats) {
      const at = c.updated_at ?? ''
      if (at > (latest.get(c.project_id) ?? '')) latest.set(c.project_id, at)
    }
    const ordered = [...projects].sort((a, b) =>
      (latest.get(b.id) ?? '').localeCompare(latest.get(a.id) ?? '') || a.name.localeCompare(b.name))
    const q = query.trim().toLowerCase()
    const all: Row[] = [
      { id: NO_PROJECT_ID, label: 'No project' },
      ...ordered.map((p) => ({ id: p.id, label: p.name })),
      { id: NEW_PROJECT, label: '+ New project…' },
    ]
    return q ? all.filter((r) => r.label.toLowerCase().includes(q)) : all
  }, [projects, chats, query])

  useEffect(() => { setIndex((i) => Math.min(i, Math.max(rows.length - 1, 0))) }, [rows.length])

  if (!isOpen) return null

  const startChat = async (pid: string) => {
    // The selected part only counts inside the project it was picked in.
    const parts = useParts.getState()
    const inThisProject = pid === useProjects.getState().selectedId
      && parts.selectedId !== null && parts.parts.some((p) => p.id === parts.selectedId)
    const s = await api.createSession(pid, 'New chat', inThisProject ? parts.selectedId : undefined)
    close()
    onOpenSession(pid, s.id)
  }

  const run = async (fn: () => Promise<void>) => {
    if (busy) return
    setBusy(true)
    try { await fn() }
    catch (e) { useToasts.getState().push(e instanceof Error ? e.message : 'Could not start the chat', 'error') }
    finally { setBusy(false) }
  }

  const pick = (row: Row | undefined) => {
    if (!row) return
    if (row.id === NEW_PROJECT) { setForm(true); return }
    void run(() => startChat(row.id))
  }

  // Local desktop app → use the OS folder picker (which includes creating a new folder natively).
  // Plain browser or remote server → open the in-app folder picker backed by the server's filesystem.
  const nativePicker = (window as { glyph?: { pickFolder?: (opts?: { defaultPath?: string }) => Promise<string> } }).glyph?.pickFolder
  const isRemote = (window as { glyph?: { connection?: { mode?: string } } }).glyph?.connection?.mode === 'remote'
  const useNativePicker = Boolean(nativePicker) && !isRemote

  const applyPickedFolder = (picked: string) => {
    if (!picked) return
    setFolder(picked)
    // Name the project after the folder you picked — but never over something you already typed.
    setName((current) => current.trim() || folderName(picked))
  }

  const browse = async () => {
    if (created || busy) return
    if (useNativePicker && nativePicker) {
      const current = folder.trim()
      const picked = current ? await nativePicker({ defaultPath: current }) : await nativePicker()
      if (picked) applyPickedFolder(picked)
      return
    }
    setPickerOpen(true)
  }

  const submitProject = () => {
    const n = name.trim()
    if (!n && !created) return
    void run(async () => {
      let p = created
      if (!p) {
        // Selected by what follows, never here: onOpenSession with the chat, or onOpenProject.
        p = await useProjects.getState().create(n, folder.trim(), { select: false })
        setCreated(p)
      }
      if (mode === 'new-project-only') { close(); onOpenProject(p.id) }
      else await startChat(p.id)
    })
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    // This dialog owns its keystrokes: ConfirmDialog listens on window and treats Enter as "yes".
    // Every key stays here (as the palette's `contain` does): ⌘K must not open the palette over this
    // dialog, ⌘. must not toggle the rail while typing. ⌘K instead closes the dialog.
    e.stopPropagation()
    if (e.key === 'Escape' || ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'k')) {
      e.preventDefault(); close(); return
    }
    if (form) {
      if (e.key === 'Enter') { e.preventDefault(); submitProject() }
      return
    }
    if (e.key === 'ArrowDown') { e.preventDefault(); setIndex((i) => Math.min(i + 1, rows.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setIndex((i) => Math.max(i - 1, 0)) }
    else if (e.key === 'Enter') { e.preventDefault(); pick(rows[index]) }
  }

  return (
    <>
      <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/60" onClick={close}>
        <div
          role="dialog"
          aria-modal="true"
          aria-label="New chat"
          className="g-glitch-in w-[min(460px,90vw)] border border-[var(--border-soft)] bg-[var(--panel)] p-4"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={onKeyDown}
          onKeyUp={(e) => e.stopPropagation()}
        >
          {form ? (
            <>
              <div className="mb-3 text-[15px] font-bold text-[var(--text)]">New project</div>
              <div className="flex flex-col gap-2">
                <Field label="Name">
                  <Input aria-label="Name" autoFocus disabled={!!created} value={name} onChange={(e) => setName(e.target.value)} />
                </Field>
                <Field label="Folder">
                  <div className="flex gap-2">
                    <Input aria-label="Folder" disabled={!!created} placeholder="/path/to/project (optional)" value={folder}
                      onChange={(e) => setFolder(e.target.value)} />
                    <Button variant="subtle" disabled={!!created || busy} onClick={() => void browse()} title="Choose or create a project folder">
                      <Icon name="project" size={13} /> Browse…
                    </Button>
                  </div>
                </Field>
              </div>
              <div className="mt-4 flex justify-end gap-2">
                <Button variant="subtle" onClick={close}>Cancel</Button>
                <Button variant="primary" disabled={busy || (!created && !name.trim())} onClick={submitProject}>Create</Button>
              </div>
            </>
          ) : (
            <>
              <Input
                autoFocus
                placeholder="Choose a project…"
                value={query}
                onChange={(e) => { setQuery(e.target.value); setIndex(0) }}
              />
              <div role="listbox" aria-label="Projects" className="mt-2 max-h-[50vh] overflow-y-auto">
                {rows.map((r, i) => (
                  <button
                    key={r.id}
                    type="button"
                    role="option"
                    aria-selected={i === index}
                    className={`block w-full px-2 py-1.5 text-left text-xs text-[var(--text)] ${
                      i === index ? 'bg-[var(--accent-soft)]' : ''}`}
                    onMouseEnter={() => setIndex(i)}
                    onClick={() => pick(r)}
                  >
                    {r.label}
                  </button>
                ))}
                {rows.length === 0 && <div className="px-2 py-1.5 text-xs text-[var(--muted)]">No match</div>}
              </div>
            </>
          )}
        </div>
      </div>
      {pickerOpen && (
        <FolderPickerDialog
          initialPath={folder}
          onSelect={(picked) => { applyPickedFolder(picked); setPickerOpen(false) }}
          onClose={() => setPickerOpen(false)}
        />
      )}
    </>
  )
}
