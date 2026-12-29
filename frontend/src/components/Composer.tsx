import { forwardRef, memo, useEffect, useImperativeHandle, useMemo, useRef, useState, type DragEvent, type ReactNode } from 'react'
import { useSessionFlags, useSessions } from '../store/sessions'
import { effortsForModel, useChatModels } from '../lib/sessionModel'
import { useProjects } from '../store/projects'
import { useSettings } from '../store/settings'
import { useParts } from '../store/parts'
import { useKnowledge } from '../store/knowledge'
import { useChoices, useComposer, useFollowVerifyDefault } from '../store/composer'
import { api } from '../lib/api'
import { slugify } from '../lib/slug'
import { parseSlash, slashCompletions } from '../lib/slash'
import { paletteChord } from '../lib/platform'
import { openCommandPalette } from './CommandPalette'
import { Icon } from './Icon'
import { SessionModelPicker, SessionWorkerPicker } from './SessionModelPicker'

// The composer (redesign A2 Task 2): one bordered field — `›  Ask Glyph …  ( / for commands )`,
// `⏎ send · ⌘K` at its right, the paperclip beside it. The row of chips that sat above it is gone:
// think, approve all, plan mode, verify and deep research are `/` commands and ⌘K entries now, and
// while one is ON it is a pill inside the field's top edge (click = off), so nothing that changes
// what a message does is ever out of sight. Where the session starts is a pill in the same place.
//
// Its own component, holding the text being typed: a keystroke re-renders this and nothing above
// it, so the conversation does not re-render on every letter.

// A file dropped/attached to the next message. Uploaded immediately; only 'ready' ones are sent.
type PendingAttachment = {
  localId: string
  name: string
  kind: 'text' | 'image' | 'unknown'
  status: 'uploading' | 'ready' | 'error'
  id?: string        // server handle (present once 'ready')
  error?: string
  warning?: string
  previewUrl?: string // object URL for image thumbnails
}

const IMAGE_EXT = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp']
const DOC_EXT = ['pdf', 'docx', 'txt', 'md', 'markdown', 'rst', 'csv', 'json', 'yaml', 'yml', 'html', 'css']
const ATTACH_ACCEPT = [...IMAGE_EXT, ...DOC_EXT].map((e) => '.' + e).join(',')

// Sentinel <option> value for a working_dir that doesn't match any part's root — e.g. a path set
// by hand before the project had parts. Shown honestly rather than silently snapped to a part.
const CUSTOM_WORKDIR = '__custom__'

const LIST_ID = 'composer-commands'

function guessKind(name: string): PendingAttachment['kind'] {
  const ext = name.split('.').pop()?.toLowerCase() ?? ''
  if (IMAGE_EXT.includes(ext)) return 'image'
  if (DOC_EXT.includes(ext)) return 'text'
  return 'unknown'
}

export type ComposerHandle = {
  /** Put text in the field (the empty session's example prompts) and hand it the keyboard. */
  fill: (text: string) => void
}

export type SendFn = (
  text: string, effort?: string, deepResearch?: boolean, depth?: string, verify?: boolean,
  attachments?: { id: string; name: string; kind: string }[],
) => void

// memo: the pane re-renders once per animation frame while a reply streams (its draft), and every prop
// here is stable (onSend and onStop come from App), so without it the pills, the memos and the `/`
// machinery re-rendered with it (final review M10b).
export const Composer = memo(forwardRef<ComposerHandle, {
  sessionId: string | null
  projectId: string | null
  disabled: boolean
  running: boolean
  /** A clarify question is waiting above — the field says to answer it there. */
  clarifying: boolean
  onSend: SendFn
  onStop: () => void
}>(function Composer({ sessionId, projectId, disabled, running, clarifying, onSend, onStop }, ref) {
  const [input, setInput] = useState('')
  const taRef = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  useImperativeHandle(ref, () => ({
    fill: (text) => { setInput(text); taRef.current?.focus() },
  }), [])

  // ---- what travels with the message (store/composer.ts), for the session on screen ----------
  const { effort, deepResearch, depth, verify } = useChoices(sessionId)
  const { autoApprove, planMode } = useSessionFlags(sessionId)
  const composer = useComposer.getState

  // Verify is OPT-IN: asking a question should not need remembering to switch anything off.
  // Only the composer's default lives here — dispatched runs (improve fixes, plan leaves,
  // github runs) carry their own verify flag and are unaffected by this setting.
  useFollowVerifyDefault()

  // Its working directory only: the whole list changes whenever any session's status does.
  const workingDirSaved = useSessions((s) => s.sessions.find((x) => x.id === sessionId)?.working_dir)

  // What a task inherits when `/think` is left on inherit: the project's level. The backend resolves
  // task > project, and below those sends nothing — the model server's own default.
  const effortInherited = useProjects(
    (s) => s.projects.find((p) => p.id === projectId)?.reasoning_effort ?? '')
  const effortInheritedFrom = 'project'

  // ---- the `/` completion list ----------------------------------------------------------------
  const skills = useKnowledge((s) => s.skills)
  // What each level measured on the configured model — the names alone do not order themselves.
  const effortHints = useSettings((s) => s.settings.effort_levels)
  const effortOptionsSetting = useSettings((s) => s.settings.effort_options)
  const sessionModel = useSessions((s) => s.sessions.find((x) => x.id === sessionId)?.model ?? '')
  const chatListing = useChatModels((s) => s.listing)
  const listedSessionEfforts = effortsForModel(chatListing, sessionModel || chatListing?.follow?.ref)
  const effortOptions = listedSessionEfforts.length ? listedSessionEfforts : effortOptionsSetting
  // Built only for text that starts with "/" — ordinary typing never builds a list.
  const items = useMemo(() => (input.startsWith('/')
    ? slashCompletions(input, {
        skills: skills.filter((s) => s.enabled).map((s) => slugify(s.name)),
        inherited: effortInherited, inheritedFrom: effortInheritedFrom, effortHints, effortOptions,
      })
    : null), [input, skills, effortInherited, effortInheritedFrom, effortHints, effortOptions])
  const [sugIdx, setSugIdx] = useState(0)
  const [dismissed, setDismissed] = useState(false)
  const listOpen = !!(items && items.length > 0 && !dismissed)
  // Back to the top whenever the rows themselves change (the partial changed).
  const listKey = items ? items.map((i) => i.value).join('\n') : ''
  useEffect(() => { setSugIdx(0) }, [listKey])
  const sel = items ? Math.min(sugIdx, Math.max(items.length - 1, 0)) : 0

  // ---- what the live region says (M11 cleanup) --------------------------------------------------
  // Opening the list or moving the arrows says the row at once — `navRef` is set right before the
  // key handler moves `sel`. Typing that narrows the list to the SAME top row says nothing new (the
  // row a screen reader already heard hasn't changed); typing that lands on a DIFFERENT row is
  // debounced ~300ms, so a burst of keystrokes gets one announcement instead of one per letter.
  const [announcement, setAnnouncement] = useState('')
  const wasOpenRef = useRef(false)
  const navRef = useRef(false)
  const lastAnnouncedRef = useRef<string | null>(null)
  useEffect(() => {
    const current = listOpen && items ? items[sel] : undefined
    if (!current) {
      wasOpenRef.current = false
      lastAnnouncedRef.current = null
      setAnnouncement('')
      return
    }
    const describe = () => `${current.label}${current.hint ? ` — ${current.hint}` : ''} (${sel + 1} of ${items!.length})`
    const justOpened = !wasOpenRef.current
    const isNav = navRef.current
    navRef.current = false
    wasOpenRef.current = true
    if (justOpened || isNav) {
      lastAnnouncedRef.current = current.value
      setAnnouncement(describe())
      return
    }
    if (current.value === lastAnnouncedRef.current) return  // same row: nothing new to say
    const t = setTimeout(() => {
      lastAnnouncedRef.current = current.value
      setAnnouncement(describe())
    }, 300)
    return () => clearTimeout(t)
  }, [items, sel, listOpen])

  // ---- where the session starts ---------------------------------------------------------------
  const [workDir, setWorkDir] = useState('')
  useEffect(() => { setWorkDir(workingDirSaved ?? '') }, [sessionId, workingDirSaved])
  // A project's parts (its repositories). Loaded here rather than assumed populated — the parts
  // store is otherwise only filled by visiting the Parts panel or by a project reset, and a
  // session's composer can easily be the first thing opened after switching projects.
  const parts = useParts((s) => s.parts)
  useEffect(() => {
    if (!projectId) return
    useParts.getState().load(projectId).catch(() => {})
  }, [projectId])
  // The part whose root matches the session's current working dir, if any. When it doesn't match
  // any part (e.g. a path set by hand before the project had parts), the selector must say so
  // honestly rather than silently snapping to one — see the CUSTOM_WORKDIR option below.
  const matchedPart = parts.find((p) => p.root_dir === workDir)
  const saveWorkDir = async (val?: string) => {
    if (!sessionId) return
    const v = (val ?? workDir).trim()
    if (v === (workingDirSaved ?? '')) return
    await useSessions.getState().setWorkingDir(sessionId, v)
  }
  // Choosing a part just picks where the session starts — shell commands and relative paths — it
  // saves through the same working_dir path as everything else. The whole project stays in scope.
  const selectPart = (partId: string) => {
    const part = parts.find((p) => p.id === partId)
    if (!part) return
    setWorkDir(part.root_dir)
    saveWorkDir(part.root_dir)
  }
  const pickFolder = async () => {
    const picker = (window as { glyph?: { pickFolder?: () => Promise<string> } }).glyph?.pickFolder
    if (!picker) return  // native dialog only available in the desktop app
    const dir = await picker()
    if (dir) { setWorkDir(dir); saveWorkDir(dir) }
  }
  // Connected to a remote server → the native folder picker would pick a LOCAL path, but the
  // agent runs on the server. Hide it; the user types a server-side path in the field instead.
  const isRemote = (window as { glyph?: { connection?: { mode?: string } } }).glyph?.connection?.mode === 'remote'

  // ---- attachments ----------------------------------------------------------------------------
  // Dropped/attached files, ephemeral to the next message. Uploaded immediately; only 'ready'
  // ones are sent. See documents/attachments.py for the backend side.
  const [attachments, setAttachments] = useState<PendingAttachment[]>([])
  const [dragActive, setDragActive] = useState(false)
  const patchAttachment = (localId: string, patch: Partial<PendingAttachment>) =>
    setAttachments((prev) => prev.map((a) => (a.localId === localId ? { ...a, ...patch } : a)))
  const addFiles = (files: File[]) => {
    if (!sessionId || !files.length) return
    for (const file of files) {
      const localId = `${Date.now()}-${Math.random().toString(36).slice(2)}`
      const kind = guessKind(file.name)
      const previewUrl = kind === 'image' ? URL.createObjectURL(file) : undefined
      setAttachments((prev) => [...prev, { localId, name: file.name, kind, status: 'uploading', previewUrl }])
      api.uploadAttachment(sessionId, file)
        .then((r) => {
          if (r.ok && r.id) patchAttachment(localId, { status: 'ready', id: r.id, kind: (r.kind as PendingAttachment['kind']) ?? kind, warning: r.warning })
          else patchAttachment(localId, { status: 'error', error: r.error ?? 'upload failed' })
        })
        .catch(() => patchAttachment(localId, { status: 'error', error: 'upload failed' }))
    }
  }
  const removeAttachment = (localId: string) =>
    setAttachments((prev) => {
      const gone = prev.find((a) => a.localId === localId)
      if (gone?.previewUrl) URL.revokeObjectURL(gone.previewUrl)
      return prev.filter((a) => a.localId !== localId)
    })
  const onDrop = (e: DragEvent) => {
    e.preventDefault()
    setDragActive(false)
    // Same as the paperclip: a message carrying files is queued as work, so they survive a run.
    if (disabled) return
    addFiles(Array.from(e.dataTransfer.files ?? []))
  }

  // Grow the textarea with its content (up to a cap) so long inputs aren't cramped. An empty field
  // is its one row, whatever it measures: one was found 200 px tall with nothing in it, pushing the
  // conversation and the status bar out of the window.
  useEffect(() => {
    const el = taRef.current
    if (!el) return
    if (!input) { el.style.height = ''; return }
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`
  }, [input])

  // Opening a session: focus the composer so you can type straight away.
  useEffect(() => {
    if (sessionId) taRef.current?.focus()
  }, [sessionId])

  const submit = () => {
    const text = input.trim()
    const ready = attachments.filter((a) => a.status === 'ready' && a.id)
    // Allow an attachment-only message ("here, look at this") — but not while files are still
    // uploading, and, while a run is going, not at all: a message diverted to the next task
    // boundary is a question, and its attachments would be dropped on the way. Text always goes.
    if ((!text && ready.length === 0) || disabled) return
    if (attachments.some((a) => a.status === 'uploading')) return
    onSend(text, effort, deepResearch, depth, verify,
      ready.length ? ready.map((a) => ({ id: a.id!, name: a.name, kind: a.kind })) : undefined)
    setInput('')
    attachments.forEach((a) => a.previewUrl && URL.revokeObjectURL(a.previewUrl))
    setAttachments([])
    // Deep research is a one-shot mode: turn it off after sending so the next message
    // is a normal chat instead of kicking off another long research run. A slash command other than
    // /research is not a message (App runs it instead of sending it, unless files ride along), so it
    // leaves research armed: `/think high` between arming and asking must not disarm it (M15).
    const cmd = parseSlash(text)
    const onlyACommand = !!cmd && cmd.name !== 'research' && ready.length === 0
    if (deepResearch && !onlyACommand) composer().setDeepResearch(sessionId, false)
  }

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (listOpen && items) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        const next = Math.min(sel + 1, items.length - 1)
        if (next !== sel) { navRef.current = true; setSugIdx(next) }
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        const prev = Math.max(sel - 1, 0)
        if (prev !== sel) { navRef.current = true; setSugIdx(prev) }
        return
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault()
        setInput(items[sel].value)
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        setDismissed(true)
        return
      }
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submit()
    }
  }

  const showPills = Boolean(sessionId) || (!disabled && parts.length >= 2) || effort || autoApprove || planMode || verify || deepResearch

  return (
    <div
      className={`px-3 pb-3 pt-2 border-t flex flex-col gap-2 ${dragActive ? 'border-[var(--accent)] bg-[var(--accent-soft)]' : 'border-[var(--border)]'}`}
      onDragOver={(e) => { if (!disabled) { e.preventDefault(); setDragActive(true) } }}
      onDragLeave={(e) => { if (e.currentTarget === e.target) setDragActive(false) }}
      onDrop={onDrop}
    >
      {dragActive && (
        <div className="text-[11px] text-[var(--accent)] flex items-center gap-1.5">
          <Icon name="paperclip" size={11} /> Drop PDFs or images to attach them to your message.
        </div>
      )}
      {clarifying && (
        <div className="text-[11px] text-[var(--accent)] flex items-center gap-1.5">
          <Icon name="session" size={11} /> Answer the question above.
        </div>
      )}
      {!disabled && parts.length < 2 && (
        <div className="flex gap-2 items-center">
          {!isRemote && (
            <button
              type="button"
              onClick={pickFolder}
              title="Choose working directory — shell commands and relative paths run here"
              className="g-press flex items-center gap-1 px-2.5 py-1 text-xs border border-[var(--border-soft)] text-[var(--muted)] hover:text-[var(--text)] hover:border-[var(--border)] shrink-0"
            >
              📁 folder
            </button>
          )}
          <input
            className="flex-1 min-w-0 bg-[var(--panel)] px-3 py-1 text-xs outline-none border border-[var(--border-soft)] focus:border-[var(--accent)] placeholder:text-[var(--faint)] text-[var(--muted)] font-mono"
            placeholder="no folder selected — local files go to ~/.glyph/workspace"
            value={workDir}
            onChange={(e) => setWorkDir(e.target.value)}
            onBlur={() => saveWorkDir()}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); (e.target as HTMLInputElement).blur() } }}
            spellCheck={false}
          />
          {workDir && (
            <button
              type="button"
              onClick={() => { setWorkDir(''); saveWorkDir('') }}
              title="Clear working directory"
              className="text-[var(--faint)] hover:text-[var(--text)] shrink-0 px-1"
            >×</button>
          )}
        </div>
      )}
      {attachments.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {attachments.map((a) => (
            <AttachmentChip key={a.localId} a={a} onRemove={() => removeAttachment(a.localId)} />
          ))}
        </div>
      )}
      <input
        ref={fileInputRef}
        type="file"
        multiple
        accept={ATTACH_ACCEPT}
        className="hidden"
        onChange={(e) => { addFiles(Array.from(e.target.files ?? [])); e.target.value = '' }}
      />

      <div className="relative min-w-0">
        {/* The field stays a textbox (ARIA in HTML allows a textarea no other role), and a textbox's
            aria-activedescendant is not reliably spoken — so the option the arrows land on is also
            said through a polite live region, mounted before it has anything to say (final review
            M11; cleanup: only on open/arrow moves or, debounced, a typed row change — see above). */}
        <div role="status" aria-live="polite" className="sr-only" data-testid="composer-list-said">
          {announcement}
        </div>
        {listOpen && items && (
          // Styled like the CLI's: the command in the accent, what it does faint beside it.
          <div
            id={LIST_ID}
            role="listbox"
            aria-label="Commands"
            className="absolute bottom-full left-0 right-0 mb-1 z-10 max-h-56 overflow-y-auto border border-[var(--border-soft)] bg-[var(--rail)] py-1 text-xs"
          >
            {items.map((c, i) => (
              <div
                key={c.value}
                id={`${LIST_ID}-${i}`}
                role="option"
                aria-selected={i === sel}
                // Keep the caret in the field: the keys that move this list live on the textarea.
                onMouseDown={(e) => { e.preventDefault(); setInput(c.value); taRef.current?.focus() }}
                onMouseEnter={() => setSugIdx(i)}
                className={`flex cursor-pointer items-baseline gap-3 px-3 py-1 ${i === sel ? 'bg-[var(--accent-soft)]' : ''}`}
              >
                <span className="shrink-0 text-[var(--accent)]">{c.label}</span>
                {/* --muted on the selected row: --faint on --accent-soft is below 4.5:1 (themes.test.ts). */}
                <span className={`min-w-0 truncate ${i === sel ? 'text-[var(--muted)]' : 'text-[var(--faint)]'}`}>{c.hint}</span>
              </div>
            ))}
          </div>
        )}

        <div className="flex flex-col rounded-xl border border-[var(--border-soft)] bg-[var(--rail)] focus-within:border-[var(--accent)]">
          {showPills && (
            <div data-testid="composer-pills" className="flex flex-wrap items-center gap-1.5 px-3 pt-2">
              {sessionId && <SessionModelPicker sessionId={sessionId} running={running} />}
              {sessionId && <SessionWorkerPicker sessionId={sessionId} />}
              {!disabled && parts.length >= 2 && (
                // A project with several parts (repositories). The whole project is always in
                // scope; this only decides where shell commands and relative paths default to.
                <label
                  className="inline-flex items-center gap-1 border border-[var(--border-soft)] px-1.5 text-[11px] text-[var(--faint)]"
                  title="Where shell commands and relative paths run by default. The whole project is in scope — the agent can read and change any part from here."
                >
                  starts in
                  <select
                    aria-label="Session starts in"
                    className="bg-transparent text-[var(--muted)] outline-none"
                    value={matchedPart?.id ?? (workDir ? CUSTOM_WORKDIR : '')}
                    onChange={(e) => selectPart(e.target.value)}
                  >
                    {!workDir && <option value="">no folder selected</option>}
                    {workDir && !matchedPart && (
                      <option value={CUSTOM_WORKDIR}>{workDir} — not a project part</option>
                    )}
                    {parts.map((p) => (
                      <option key={p.id} value={p.id} title={p.root_dir}>{p.name}</option>
                    ))}
                  </select>
                </label>
              )}
              {effort && (
                <StatusPill
                  label={`Turn off think (${effort})`}
                  title={`Thinking at ${effort} on the next tasks — click to go back to inheriting${effortInherited ? ` ${effortInherited} from the ${effortInheritedFrom}` : ''}. /think <level> sets it.`}
                  onClick={() => composer().setEffort(sessionId, '')}
                >think · {effort}</StatusPill>
              )}
              {autoApprove && (
                <StatusPill
                  label="Turn off approve all"
                  title="Approve all: on — python/shell runs without asking in this session (click to turn off)"
                  onClick={() => composer().setAutoApprove(sessionId, false)}
                >approve all</StatusPill>
              )}
              {planMode && (
                <StatusPill
                  label="Turn off plan mode"
                  title="Plan mode: on — the agent writes a task tree first and asks before it starts (click to turn off)"
                  onClick={() => composer().setPlanMode(sessionId, false)}
                >plan mode</StatusPill>
              )}
              {verify && (
                <StatusPill
                  label="Turn off verify"
                  title="Verify before done: on — independent verification catches mistakes (but takes longer). Click to turn off."
                  onClick={() => composer().setVerify(sessionId, false)}
                >verify</StatusPill>
              )}
              {deepResearch && (
                <span className="inline-flex items-center gap-1">
                  <StatusPill
                    label="Turn off deep research"
                    title="Deep research: on for the next message (click to turn off)"
                    onClick={() => composer().setDeepResearch(sessionId, false)}
                  >deep research</StatusPill>
                  <select
                    aria-label="Research depth"
                    title="How deep should it go?"
                    className="border border-[var(--border-soft)] bg-transparent px-1 text-[11px] text-[var(--muted)] outline-none focus:border-[var(--accent)]"
                    value={depth}
                    onChange={(e) => composer().setDepth(sessionId, e.target.value)}
                  >
                    <option value="hurtig">Quick</option>
                    <option value="grundig">Thorough</option>
                    <option value="udtømmende">Exhaustive</option>
                  </select>
                </span>
              )}
            </div>
          )}

          <div className="flex items-end gap-2.5 px-3.5 py-2.5 min-w-0">
            <span data-testid="composer-prompt" aria-hidden="true" className="shrink-0 py-0.5 text-sm text-[var(--accent)]">›</span>
            <textarea
              ref={taRef}
              aria-label="Message to Glyph"
              aria-autocomplete="list"
              aria-controls={listOpen ? LIST_ID : undefined}
              aria-activedescendant={listOpen ? `${LIST_ID}-${sel}` : undefined}
              className="g-no-ring flex-1 min-w-0 bg-transparent py-0.5 text-sm leading-relaxed text-[var(--text)] outline-none placeholder:text-[var(--faint)] resize-none"
              rows={1}
              placeholder={
                disabled ? 'Select or create a session first…'
                  // Deliberately does not promise which: a message goes to the running conversation
                  // when it can take one and becomes the next task otherwise, and only the server
                  // knows which. What actually happened is said back after sending.
                  : running ? 'Write while it works…'
                  : 'Ask Glyph … ( / for commands )'
              }
              value={input}
              // NOT disabled while running. The whole path behind this box exists — the route calls
              // engine.user_said, which hands a message to the running conversation when one is
              // going and queues it as the next task otherwise — and it was reachable from nowhere,
              // because the one control that reaches it was switched off for the entire run.
              disabled={disabled}
              onChange={(e) => { setInput(e.target.value); setDismissed(false) }}
              onKeyDown={onKeyDown}
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              // Usable mid-run: a message carrying files is queued as work rather than answered
              // between tasks (engine.user_said), so the files survive.
              disabled={disabled}
              aria-label="Attach files"
              title={running ? 'Attach PDFs or images — a message with files is queued as the next task'
                             : 'Attach PDFs or images'}
              className="g-press inline-flex shrink-0 items-center justify-center py-0.5 min-h-[44px] min-w-[44px] md:min-h-0 md:min-w-0 text-[var(--faint)] hover:text-[var(--text)] disabled:opacity-40"
            >
              <Icon name="paperclip" size={14} />
            </button>
            {/* Send AND Stop while it runs: they are different intentions. Stop throws away what the
                current task was doing; sending is a question, answered between tasks. */}
            {running && (
              <button
                type="button"
                onClick={onStop}
                className="g-press flex shrink-0 items-center justify-center gap-1 py-0.5 min-h-[44px] min-w-[44px] md:min-h-0 md:min-w-0 text-[11px] text-[var(--danger)] hover:brightness-125"
              >
                <Icon name="stop" size={12} /> Stop
              </button>
            )}
            <span className="flex shrink-0 items-center gap-1 py-0.5 text-[11px] text-[var(--faint)]">
              <button
                type="button"
                aria-label="Send"
                onClick={submit}
                disabled={disabled || (running && !input.trim())}
                className="g-press inline-flex items-center justify-center gap-1 min-h-[44px] min-w-[44px] md:min-h-0 md:min-w-0 hover:text-[var(--text)] disabled:opacity-40"
              >
                <span aria-hidden="true">⏎</span> send
              </button>
              <span aria-hidden="true">·</span>
              <button
                type="button"
                aria-label="Open command palette"
                title="Every command, toggle and destination"
                onClick={openCommandPalette}
                className="g-press inline-flex items-center justify-center min-h-[44px] min-w-[44px] md:min-h-0 md:min-w-0 hover:text-[var(--text)]"
              >
                {paletteChord()}
              </button>
            </span>
          </div>
        </div>
      </div>
    </div>
  )
}))

// A switch that is ON, shown where the message is written. Clicking it turns it off.
function StatusPill({ label, title, onClick, children }: {
  label: string; title: string; onClick: () => void; children: ReactNode
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={title}
      onClick={onClick}
      className="g-press inline-flex items-center gap-1 border border-[var(--border-soft)] bg-[var(--accent-soft)] px-1.5 text-[11px] text-[var(--accent-2)] hover:text-[var(--text)]"
    >
      {children}
      <span aria-hidden="true" className="text-[var(--muted)]">×</span>
    </button>
  )
}

function AttachmentChip({ a, onRemove }: { a: PendingAttachment; onRemove: () => void }) {
  const border = a.status === 'error' ? 'border-[var(--danger)]' : 'border-[var(--border-soft)]'
  return (
    <span
      className={`flex items-center gap-1.5 border ${border} bg-[var(--panel)] pl-1.5 pr-1 py-1 text-xs max-w-[220px]`}
      title={a.error || a.warning || a.name}
    >
      {a.previewUrl
        ? <img src={a.previewUrl} alt="" className="w-5 h-5 object-cover shrink-0" />
        : <Icon name="file" size={13} />}
      <span className="truncate text-[var(--muted)]">{a.name}</span>
      {a.status === 'uploading' && <Icon name="hourglass" size={12} />}
      {a.status === 'error' && <span className="text-[var(--danger)] text-[10px] shrink-0">failed</span>}
      {a.status === 'ready' && a.warning && <span className="text-[var(--faint)] text-[10px] shrink-0">no text</span>}
      <button type="button" onClick={onRemove} title="Remove" className="text-[var(--faint)] hover:text-[var(--text)] px-0.5 shrink-0">×</button>
    </span>
  )
}
