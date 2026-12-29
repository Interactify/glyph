import { memo, useEffect, useMemo, useState } from 'react'
import { Icon } from './Icon'
import { CopyBtn } from './CopyBtn'
import { api } from '../lib/api'
import { fmtClock } from '../lib/time'
import { STATUS_GLYPH, WAITING_GLYPH } from '../lib/status'
import { useFlipped } from '../motion/useFlip'
import { sshHost } from '../lib/sshHost'
import {
  actionLabel, actionView, browserAction, displayToolName, foldedLine, SHOWN_CHARS,
  type ActionStatus, type Block, type Note,
} from '../lib/actionView'
import { langFromPath, parseCompletedFileWrite } from '../lib/streamFileWrite'
import { fmtBytes } from '../lib/fileCockpit'
import { FileCodeView } from './FileWriteView'

export const fmtMs = (ms?: number) => (ms == null ? '' : ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`)

export type ToolActionData = {
  /** The tool call's id — also the name of its saved screenshot. */
  id?: string
  tool: string
  args?: string | null
  result?: Record<string, unknown> | null
  status: ActionStatus
  summary?: string | null
  ms?: number | null
  at?: number | null
  url?: string | null
  hasShot?: boolean
  hasVideo?: boolean
  /** How far a running call has got ("step 12/40"). Shown only while it runs. */
  progress?: string | null
  /** A running call that has not begun (a background delegate waiting for writers or a slot):
   *  drawn as waiting, never as work in progress. Only while it runs. */
  waiting?: boolean
}

const NOTE_STYLE: Record<Note['tone'], { background: string; color: string }> = {
  info: { background: 'var(--panel)', color: 'var(--muted)' },
  warn: { background: 'var(--warn-bg)', color: 'var(--warn)' },
  danger: { background: 'var(--danger-bg)', color: 'var(--danger)' },
}

function DetailBlock({ block }: { block: Block }) {
  const cut = block.text.length > SHOWN_CHARS
  const shown = cut ? block.text.slice(0, SHOWN_CHARS) : block.text
  const color = block.tone === 'danger' ? 'var(--danger)' : block.tone === 'warn' ? 'var(--warn)' : 'var(--muted)'
  return (
    <div className="min-w-0">
      <div className="flex items-center gap-2 mb-0.5">
        <span className="eyebrow">{block.label}</span>
        <CopyBtn text={block.text} title={`Copy ${block.label.toLowerCase()}`} />
      </div>
      <pre className="whitespace-pre-wrap break-words text-[11px] rounded px-2 py-1 max-h-64 overflow-auto"
           style={{ background: 'var(--rail)', color }}>{shown}</pre>
      {cut && (
        <div className="text-[10px] mt-0.5" style={{ color: 'var(--faint)' }}>
          Showing the first {SHOWN_CHARS.toLocaleString('en')} of {block.text.length.toLocaleString('en')} characters
          {' — copy takes all of it.'}
        </div>
      )}
    </div>
  )
}

function Shot({ sessionId, toolId }: { sessionId: string; toolId: string }) {
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const src = api.screenshotUrl(sessionId, toolId) + (attempt ? `?try=${attempt}` : '')
  return (
    <div className="min-w-0">
      <div className="eyebrow mb-0.5">Screenshot</div>
      {failed ? (
        // Written to disk right after the step returns — so a step opened the instant it finished
        // can be ahead of its picture. Say so, and let it be asked for again.
        <div className="text-[11px]" style={{ color: 'var(--faint)' }}>
          The picture is not saved yet.
          <button type="button" className="ml-2 underline"
                  onClick={() => { setFailed(false); setAttempt((n) => n + 1) }}>try again</button>
        </div>
      ) : (
        <a href={src} target="_blank" rel="noreferrer">
          <img src={src} alt="What the page looked like after this step" loading="lazy"
               className="max-w-full max-h-72 rounded border" style={{ borderColor: 'var(--border-soft)' }}
               onError={() => setFailed(true)} />
        </a>
      )}
    </div>
  )
}

// The clip is its own file on the server, served with byte ranges so a browser can seek in it. No
// autoplay: a 5 s clip that starts by itself in a long conversation is noise, and phones refuse it.
function Clip({ sessionId, toolId }: { sessionId: string; toolId: string }) {
  const [failed, setFailed] = useState(false)
  const src = api.videoUrl(sessionId, toolId)
  return (
    <div className="min-w-0">
      <div className="eyebrow mb-0.5">Video</div>
      {failed ? (
        <div className="text-[11px]" style={{ color: 'var(--faint)' }}>The video file is not available.</div>
      ) : (
        <div className="max-w-full">
          <video controls playsInline preload="metadata" src={src}
                 className="max-w-full max-h-80 rounded border" style={{ borderColor: 'var(--border-soft)' }}
                 onError={() => setFailed(true)} />
        </div>
      )}
    </div>
  )
}

const REPLACED_FILE_BLOCKS = new Set([
  'write — file', 'append — file', 'edit — file', 'File',
  'Content written', 'Content appended', 'Replaced', 'With',
])

/** Everything one action asked for and got back — the same view wherever an action is listed. */
export function ActionDetail({ action, sessionId, withClip = true }: { action: ToolActionData; sessionId?: string | null; withClip?: boolean }) {
  const view = useMemo(
    () => actionView({ tool: action.tool, args: action.args, result: action.result ?? undefined,
                       status: action.status, summary: action.summary }),
    [action.tool, action.args, action.result, action.status, action.summary])
  const fileWrite = useMemo(
    () => parseCompletedFileWrite(action.tool, action.args),
    [action.tool, action.args])
  const blocks = useMemo(
    () => (fileWrite ? view.blocks.filter((b) => !REPLACED_FILE_BLOCKS.has(b.label)) : view.blocks),
    [fileWrite, view.blocks])
  const { badge } = useMemo(() => langFromPath(fileWrite?.path ?? ''), [fileWrite?.path])
  const [raw, setRaw] = useState(false)
  const rawResult = useMemo(() => {
    if (!raw || !action.result) return ''
    try { return JSON.stringify(action.result, null, 2) } catch { return String(action.result) }
  }, [raw, action.result])
  const copyText = fileWrite ? (fileWrite.kind === 'edit' ? fileWrite.replace || fileWrite.find : fileWrite.content) : ''
  return (
    <div className="mt-1 space-y-1.5 min-w-0" data-action-detail="">
      {view.notes.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {view.notes.map((n, i) => (
            <span key={i} className="sys rounded px-1.5 py-0.5 text-[10.5px]" style={NOTE_STYLE[n.tone]}>{n.text}</span>
          ))}
        </div>
      )}
      {fileWrite && (
        <div className="min-w-0 border border-[var(--border)] bg-[var(--panel)] overflow-hidden" data-file-detail={fileWrite.kind}>
          <div className="flex items-center gap-2 border-b border-[var(--border)] px-2.5 py-1 text-[11px] min-w-0">
            <Icon name="file" size={11} className="shrink-0 text-[var(--faint)]" />
            <span className="font-mono truncate text-[var(--text)] flex-1 min-w-0" title={fileWrite.path}>
              {fileWrite.path || '(unnamed file)'}
            </span>
            {badge && (
              <span className="sys shrink-0 border border-[var(--border)] px-1 py-0.25 text-[9.5px] text-[var(--faint)]">
                {badge}
              </span>
            )}
            <span className="sys shrink-0 text-[10px] text-[var(--faint)]">
              {fileWrite.kind === 'edit' ? (
                <span className="inline-flex items-center gap-1">
                  {fileWrite.addedLines > 0 && <span style={{ color: 'var(--success)' }}>+{fileWrite.addedLines}</span>}
                  {fileWrite.removedLines > 0 && <span style={{ color: 'var(--danger)' }}>-{fileWrite.removedLines}</span>}
                </span>
              ) : (
                `${fileWrite.lines} ${fileWrite.lines === 1 ? 'line' : 'lines'} · ${fmtBytes(fileWrite.bytes)}`
              )}
            </span>
            {copyText && <CopyBtn text={copyText} title="Copy file content" />}
          </div>
          <FileCodeView file={fileWrite} live={action.status === 'running'} />
        </div>
      )}
      {blocks.map((b, i) => <DetailBlock key={`${b.label}-${i}`} block={b} />)}
      {/* hasVideo only: an ok render can have no session copy (outside a run, or the copy failed),
          and a player built from ok alone showed a broken video. Every surface carries the flag. */}
      {withClip && sessionId && action.id && action.hasVideo && (
        <Clip sessionId={sessionId} toolId={action.id} />
      )}
      {action.hasShot && sessionId && action.id && <Shot sessionId={sessionId} toolId={action.id} />}
      {(action.args || action.result) && (
        <button type="button" className="text-[10px] underline" style={{ color: 'var(--faint)' }}
                onClick={() => setRaw((v) => !v)}>
          {raw ? 'hide the raw call' : 'show the raw call'}
        </button>
      )}
      {raw && (
        <>
          {action.args && <DetailBlock block={{ label: 'Raw arguments', text: action.args }} />}
          {rawResult && <DetailBlock block={{ label: 'Raw result', text: rawResult }} />}
        </>
      )}
    </div>
  )
}

// The steps the person has open, by call id and start time (local models reuse ids like `call_0`,
// so the id alone would open a later call too). A row is unmounted and mounted again when the
// conversation regroups it — a lone step becoming part of a burst — and its open state went with it:
// the step being read folded away when the next one started. A key is kept while an open row holds
// it, and dropped a tick after the last one goes: long enough for the regrouped row to take it over,
// never long enough to open a row that comes back later on its own.
const opened = new Set<string>()
const holders = new Map<string, number>()
const openKey = (id?: string | null, at?: number | null) => (id && at != null ? `${id}@${at}` : '')
/** Whether the person has this step open. */
export function wasOpened(id?: string | null, at?: number | null): boolean {
  const k = openKey(id, at)
  return !!k && opened.has(k)
}

/**
 * One action as a line you can open. Folded it says which tool, what it was about (the command, the
 * file, the page) and how it ended; opened it shows what was asked and what came back — while it is
 * still running too, because "which command is it running" is the question a long step raises.
 *
 * The folded line is ONE line, as the Terminal Night artboard draws it: the status glyph (✓ / ✗ /
 * the running ■ under the g-scan band — lib/status STATUS_GLYPH, which never shows ✓ for anything but
 * done), the tool in accent-2, what it was about in --muted, and the duration right-aligned in
 * --faint. When it ran and where it ended up (a page's URL) moved into the opened view; the time is
 * also the line's tooltip. Motion is by class and static, except the flip: a row seen running pops
 * its ✓ (g-done) or flashes its border (g-fail) when it settles — history never replays.
 */
export const ToolActionRow = memo(function ToolActionRow({
  action, sessionId, className,
}: { action: ToolActionData; sessionId?: string | null; className?: string }) {
  const [open, setOpen] = useState(() => wasOpened(action.id, action.at))
  const toggle = () => {
    const k = openKey(action.id, action.at)
    // Closing forgets it only when no other view of the same step still has it open.
    if (k && open && (holders.get(k) ?? 0) <= 1) opened.delete(k)
    setOpen(!open)
  }
  const { status } = action
  const heldKey = open ? openKey(action.id, action.at) : ''
  useEffect(() => {
    const k = heldKey
    if (!k) return
    // Registered by whoever holds it — also when the key changes under an open row (a live row's
    // start time replaced by the recorded one when the timeline arrives).
    opened.add(k)
    holders.set(k, (holders.get(k) ?? 0) + 1)
    return () => {
      holders.set(k, (holders.get(k) ?? 1) - 1)
      setTimeout(() => { if (!((holders.get(k) ?? 0) > 0)) { opened.delete(k); holders.delete(k) } }, 0)
    }
  }, [heldKey])
  const flipped = useFlipped(status)
  const waiting = status === 'running' && !!action.waiting
  const mark = waiting ? WAITING_GLYPH : STATUS_GLYPH[status] ?? STATUS_GLYPH.running
  const subAction = action.tool === 'browser' ? browserAction(action.args) : undefined
  const host = action.tool === 'shell' ? sshHost(action.args || undefined) : null
  const label = useMemo(() => actionLabel(action.tool, action.args, action.summary),
                        [action.tool, action.args, action.summary])
  const fileWrite = useMemo(() => parseCompletedFileWrite(action.tool, action.args),
                            [action.tool, action.args])
  const canOpen = !!(action.args && action.args !== '{}') || !!action.result || status === 'running' || status === 'stopped'
  const { main, ending } = foldedLine(label, action.args)
  const running = status === 'running'
  return (
    <div className={className ?? 'max-w-[760px] min-w-0 text-xs text-[var(--muted)] break-words'}>
      <button
        type="button"
        disabled={!canOpen}
        aria-expanded={canOpen ? open : undefined}
        onClick={toggle}
        title={action.at != null ? fmtClock(action.at) : undefined}
        className={`g-row w-full flex items-center gap-2.5 text-left px-2 py-1 border min-w-0 ${
          running && !waiting ? 'g-scan border-[var(--border-soft)]' : 'border-[var(--border)]'} ${
          flipped && status === 'error' ? 'g-fail' : ''} ${
          canOpen ? 'hover:text-[var(--text)] hover:bg-[var(--panel)] cursor-pointer' : 'cursor-default'}`}
      >
        <span data-status-glyph="" role="img" aria-label={mark.label}
              title={status === 'stopped' ? 'Stopped before it returned' : undefined}
              className={`shrink-0 ${mark.cls} ${flipped && status === 'done' ? 'g-done' : ''}`}>
          {mark.glyph}
        </span>
        <span className="text-[var(--accent-2)] shrink-0" title={action.tool}>{displayToolName(action.tool)}</span>
        {host && (
          <span className="shrink-0 inline-flex items-center gap-0.5 text-[var(--info)]" title={`Ran on ${host}`}>
            <Icon name="globe" size={11} /> {host}
          </span>
        )}
        {subAction && <span className="text-[var(--accent)] shrink-0">{subAction}</span>}
        <span className="text-[var(--muted)] flex-1 truncate min-w-0">{main}</span>
        {fileWrite && status !== 'error' && (fileWrite.addedLines > 0 || fileWrite.removedLines > 0) && (
          <span className="sys shrink-0 inline-flex items-center gap-1 text-[10.5px]">
            {fileWrite.addedLines > 0 && <span style={{ color: 'var(--success)' }}>+{fileWrite.addedLines}</span>}
            {fileWrite.removedLines > 0 && <span style={{ color: 'var(--danger)' }}>-{fileWrite.removedLines}</span>}
          </span>
        )}
        {ending && <span className="shrink-0 max-w-[40%] truncate text-[var(--faint)]">{ending}</span>}
        {running && action.progress && (
          <span className="sys shrink-0 text-[var(--faint)]">{action.progress}</span>
        )}
        {!running && action.ms != null && (
          <span className="sys ml-auto shrink-0 text-[var(--faint)]">{fmtMs(action.ms)}</span>
        )}
      </button>
      {/* The clip is the result, so it is never behind a click: the person made two videos on
          2026-10-09 and saw no player, because it lived only in the collapsed details. */}
      {sessionId && action.id && action.hasVideo && (
        <div className="ml-[22px]"><Clip sessionId={sessionId} toolId={action.id} /></div>
      )}
      {open && canOpen && (
        <div className="ml-[22px]">
          {(action.at != null || action.url) && (
            <div className="sys mt-1 flex gap-2 text-[var(--faint)] min-w-0">
              {action.at != null && <span className="shrink-0">{fmtClock(action.at)}</span>}
              {action.url && <span className="truncate">{action.url}</span>}
            </div>
          )}
          <ActionDetail action={action} sessionId={sessionId} withClip={false} />
        </div>
      )}
    </div>
  )
})
