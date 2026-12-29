import { useEffect, useState } from 'react'
import { useSessionModel, useSessionWorkerEffort, useSessionWorkerModel, useSessions } from '../store/sessions'
import { useSettings } from '../store/settings'
import { canModelsCoexist, useRouterStatus } from '../store/routerStatus'
import { effortLevelsFor } from '../lib/effort'
import { api } from '../lib/api'
import {
  WORKER_SAME,
  chooseModel,
  chooseWorkerModel,
  compactContext,
  effortsForModel,
  findModel,
  modelIdOf,
  useChatModels,
} from '../lib/sessionModel'
import { splitRef } from '../lib/modelServers'
import type { ChatModel, ChatServer } from '../lib/api'

// The conversation's model, as the first pill in the composer row. "Follow Settings (<id>)" until
// one is chosen. The menu is a popover on a desktop and a bottom sheet on a phone (same markup, the
// `md:` classes decide), grouped by the server that runs each model.

const DOT: Record<string, string> = {
  ready: 'bg-[var(--success)]',
  loading: 'bg-[var(--warning)]',
  stopped: 'bg-[var(--faint)]',
}

function videoNote(m: ChatModel): string | null {
  if (m.concurrent_with_video === true) return 'runs beside video'
  if (m.concurrent_with_video === false) return 'waits for video'
  return null
}

function ModelOptionRow({
  server,
  model: m,
  selected,
  onPick,
}: {
  server: ChatServer
  model: ChatModel
  selected: boolean
  onPick: (ref: string, targetNodes?: string[]) => void
}) {
  const note = videoNote(m)
  const activeNodes = (m.status === 'ready' || m.status === 'loading') && m.nodes && m.nodes.length > 0
    ? m.nodes
    : []
  const multiPlacements = m.status === 'stopped' && m.placements && m.placements.length > 1
    ? m.placements
    : []

  return (
    <div className="flex flex-col">
      <button
        type="button"
        role="option"
        aria-selected={selected}
        onClick={() => onPick(m.ref)}
        className={`flex w-full min-h-[44px] items-center gap-2 px-2 text-left md:min-h-0 md:py-1 hover:bg-[var(--accent-soft)] ${selected ? 'text-[var(--accent)]' : 'text-[var(--text)]'}`}
      >
        <span
          data-testid={`status-${m.status ?? 'unknown'}`}
          title={m.status ?? 'status unknown'}
          className={`inline-block h-2 w-2 shrink-0 rounded-full ${DOT[m.status ?? ''] ?? 'border border-[var(--faint)]'}`}
        />
        <span className="min-w-0 flex-1 truncate">{m.id}</span>
        {activeNodes.length > 0 && (
          <span
            data-testid={`node-badge-${m.id}`}
            title={`Running on ${activeNodes.join(' + ')}`}
            className="shrink-0 border border-[var(--border-soft)] px-1 text-[10px] text-[var(--accent)]"
          >
            {activeNodes.join('+')}
          </span>
        )}
        {note && <span className="shrink-0 text-[10px] text-[var(--faint)]">{note}</span>}
        {m.context ? <span className="shrink-0 text-[var(--muted)]">{compactContext(m.context)}</span> : null}
      </button>
      {multiPlacements.length > 0 && (
        <div
          data-testid={`start-nodes-${m.id}`}
          className="flex flex-wrap items-center gap-1 pl-6 pr-2 pb-1 text-[10px] text-[var(--faint)]"
        >
          <span>start on:</span>
          {multiPlacements.map((p) => {
            const label = p.nodes.join(' + ')
            return (
              <button
                key={label}
                type="button"
                title={`Start ${m.id} on ${label} (${server.name})`}
                onClick={(e) => {
                  e.stopPropagation()
                  onPick(m.ref, p.nodes)
                }}
                className="g-press border border-[var(--border-soft)] px-1.5 py-0.5 text-[10px] text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--accent)]"
              >
                {label}
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

export function SessionModelPicker({ sessionId, running }: { sessionId: string; running: boolean }) {
  const model = useSessionModel(sessionId)
  const listing = useChatModels((s) => s.listing)
  const fromNext = useChatModels((s) => Boolean(s.fromNext[sessionId]))
  const [open, setOpen] = useState(false)

  useEffect(() => { void useChatModels.getState().load() }, [])
  // The note lasts until the run that was going when the model changed has ended.
  useEffect(() => { if (!running) useChatModels.getState().clearFromNext(sessionId) }, [running, sessionId])
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const followId = listing?.follow.ref ? modelIdOf(listing.follow.ref) : ''
  const label = model ? modelIdOf(model) : `Follow Settings${followId ? ` (${followId})` : ''}`
  const known = !model || findModel(listing, model) !== null

  const pick = async (ref: string, targetNodes?: string[]) => {
    setOpen(false)
    await chooseModel(sessionId, ref, targetNodes)
  }

  return (
    <span className="relative inline-flex items-center gap-1.5">
      <button
        type="button"
        aria-label="Conversation model"
        aria-haspopup="listbox"
        aria-expanded={open}
        title={`${label} — ${known ? 'the model this conversation runs on' : 'no longer listed — runs fall back to Settings'}`}
        onClick={() => { setOpen((o) => !o); void useChatModels.getState().load() }}
        className="g-press inline-flex max-w-full items-center gap-1 border border-[var(--border-soft)] px-1.5 text-[11px] text-[var(--muted)] hover:text-[var(--text)]"
      >
        <span className="truncate">{label}</span>
        <span aria-hidden="true" className="shrink-0 text-[var(--faint)]">▾</span>
      </button>
      {fromNext && running && <span className="text-[11px] text-[var(--faint)]">from the next message</span>}
      {open && (
        <>
          {/* Behind the menu: a tap outside closes it; a dimmed scrim on a phone only. */}
          <div data-testid="model-menu-scrim" className="fixed inset-0 z-40 bg-black/50 md:bg-transparent" onClick={() => setOpen(false)} />
          <div
            data-testid="model-menu"
            role="listbox"
            aria-label="Models"
            className="fixed inset-x-0 bottom-0 z-50 max-h-[70vh] overflow-y-auto border-t border-[var(--border)] bg-[var(--panel)] p-2 text-[12px] md:absolute md:inset-x-auto md:bottom-full md:left-0 md:mb-1 md:w-80 md:max-h-80 md:border"
          >
            <button
              type="button" role="option" aria-selected={!model}
              onClick={() => pick('')}
              className={`flex w-full min-h-[44px] items-center px-2 text-left md:min-h-0 md:py-1 hover:bg-[var(--accent-soft)] ${!model ? 'text-[var(--accent)]' : 'text-[var(--text)]'}`}
            >
              Follow Settings{followId ? ` (${followId})` : ''}
            </button>
            {listing?.servers.map((s) => (
              <div key={s.id} className={s.reachable ? '' : 'opacity-60'}>
                <div className="px-2 pt-2 text-[11px] uppercase tracking-wide text-[var(--faint)]">
                  {s.name}{!s.reachable && ' · could not reach'}
                </div>
                {s.reachable && s.models.map((m) => (
                  <ModelOptionRow
                    key={m.ref}
                    server={s}
                    model={m}
                    selected={m.ref === model}
                    onPick={(ref, nodes) => void pick(ref, nodes)}
                  />
                ))}
              </div>
            ))}
          </div>
        </>
      )}
    </span>
  )
}

/**
 * Per-session worker/sub-agent model picker.
 * Option 1A: defaults to Settings' execution_model when set, otherwise follows the conversation's
 * main model. Allows pairing e.g. a planner on Node 1 with a worker on Node 2 per chat.
 */
export function SessionWorkerPicker({ sessionId }: { sessionId: string }) {
  const mainModel = useSessionModel(sessionId)
  const workerModel = useSessionWorkerModel(sessionId)
  const workerEffort = useSessionWorkerEffort(sessionId)
  const globalWorkerEffort = useSettings(
    (s) => s.settings.role_reasoning_effort?.execution ?? s.settings.worker_reasoning_effort ?? ''
  )
  const listing = useChatModels((s) => s.listing)
  const routerByServer = useRouterStatus((s) => s.byServer)
  const [open, setOpen] = useState(false)

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const followWorkerRef = listing?.follow_worker?.ref || ''
  const followWorkerId = followWorkerRef ? modelIdOf(followWorkerRef) : ''

  const effectiveMainRef = mainModel || listing?.follow.ref || ''
  const effectiveWorkerRef =
    workerModel === WORKER_SAME
      ? effectiveMainRef
      : workerModel || followWorkerRef || effectiveMainRef

  const [mainSid, mainPlain] = splitRef(effectiveMainRef)
  const [workerSid, workerPlain] = splitRef(effectiveWorkerRef)
  const coexist =
    mainSid && workerSid && mainSid === workerSid && mainPlain && workerPlain && mainPlain !== workerPlain
      ? canModelsCoexist(routerByServer[mainSid], mainPlain, workerPlain)
      : null

  const label =
    workerModel === WORKER_SAME
      ? 'same as main'
      : workerModel
        ? modelIdOf(workerModel)
        : followWorkerId
          ? followWorkerId
          : 'same as main'

  const pick = async (ref: string, targetNodes?: string[]) => {
    setOpen(false)
    await chooseWorkerModel(sessionId, ref, targetNodes)
  }

  const pickEffort = async (level: string) => {
    const res = await api.setSessionWorkerEffort(sessionId, level)
    if (res.ok) {
      useSessions.getState().setFlags(sessionId, { worker_reasoning_effort: level })
    }
  }

  const effectiveWorkerEffort = workerEffort || globalWorkerEffort
  const workerEffortOptions = effortLevelsFor(effortsForModel(listing, effectiveWorkerRef), workerEffort)

  return (
    <span className="relative inline-flex items-center gap-1">
      <button
        type="button"
        data-testid="session-worker-picker"
        aria-label="Worker model"
        aria-haspopup="listbox"
        aria-expanded={open}
        title={
          coexist === false
            ? `Sub-agents: ${label} — cannot run simultaneously with ${mainPlain} on this cluster (models will swap)`
            : `Sub-agent / worker model: ${label}`
        }
        onClick={() => { setOpen((o) => !o); void useChatModels.getState().load() }}
        className={`g-press inline-flex max-w-full items-center gap-1 border px-1.5 text-[11px] hover:text-[var(--text)] ${
          coexist === false
            ? 'border-[var(--warn)] text-[var(--warn)]'
            : 'border-[var(--border-soft)] text-[var(--muted)]'
        }`}
      >
        <span className="text-[var(--faint)]">worker:</span>
        <span className="truncate">{label}</span>
        {effectiveWorkerEffort && (
          <span data-testid="worker-effort-badge" className="shrink-0 text-[10px] text-[var(--faint)]">
            · {effectiveWorkerEffort}
          </span>
        )}
        {coexist === false && <span aria-hidden="true" data-testid="worker-coexist-warn">!</span>}
        <span aria-hidden="true" className="shrink-0 text-[var(--faint)]">▾</span>
      </button>
      {open && (
        <>
          <div data-testid="worker-menu-scrim" className="fixed inset-0 z-40 bg-black/50 md:bg-transparent" onClick={() => setOpen(false)} />
          <div
            data-testid="worker-menu"
            role="listbox"
            aria-label="Worker models"
            className="fixed inset-x-0 bottom-0 z-50 max-h-[70vh] overflow-y-auto border-t border-[var(--border)] bg-[var(--panel)] p-2 text-[12px] md:absolute md:inset-x-auto md:bottom-full md:left-0 md:mb-1 md:w-80 md:max-h-80 md:border"
          >
            {coexist === false && (
              <div className="mb-1.5 border border-[var(--warn)] px-2 py-1 text-[11px] text-[var(--warn)]">
                {mainPlain} and {workerPlain} cannot run simultaneously on this cluster — models will swap.
              </div>
            )}
            <div className="mb-1.5 border-b border-[var(--border-soft)] pb-1.5">
              <div className="px-2 pb-1 text-[10px] uppercase tracking-wide text-[var(--faint)]">
                Worker thinking{!workerEffort && globalWorkerEffort ? ` (Settings: ${globalWorkerEffort})` : ''}
              </div>
              <div className="flex flex-wrap gap-1 px-1.5" role="group" aria-label="Worker thinking depth">
                {['', ...workerEffortOptions].map((lvl) => {
                  const active = workerEffort === lvl
                  return (
                    <button
                      key={lvl || 'inherit'}
                      type="button"
                      data-testid={`worker-effort-${lvl || 'inherit'}`}
                      aria-pressed={active}
                      onClick={() => void pickEffort(lvl)}
                      className={`g-press border px-1.5 py-0.5 text-[11px] ${
                        active
                          ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]'
                          : 'border-[var(--border-soft)] text-[var(--muted)] hover:text-[var(--text)]'
                      }`}
                    >
                      {lvl || 'inherit'}
                    </button>
                  )
                })}
              </div>
            </div>
            <button
              type="button" role="option" aria-selected={!workerModel}
              onClick={() => void pick('')}
              className={`flex w-full min-h-[44px] items-center px-2 text-left md:min-h-0 md:py-1 hover:bg-[var(--accent-soft)] ${!workerModel ? 'text-[var(--accent)]' : 'text-[var(--text)]'}`}
            >
              Follow Settings{followWorkerId ? ` (${followWorkerId})` : ' (same as main)'}
            </button>
            {followWorkerId && (
              <button
                type="button" role="option" aria-selected={workerModel === WORKER_SAME}
                onClick={() => void pick(WORKER_SAME)}
                className={`flex w-full min-h-[44px] items-center px-2 text-left md:min-h-0 md:py-1 hover:bg-[var(--accent-soft)] ${workerModel === WORKER_SAME ? 'text-[var(--accent)]' : 'text-[var(--text)]'}`}
              >
                Same as main
              </button>
            )}
            {listing?.servers.map((s) => (
              <div key={s.id} className={s.reachable ? '' : 'opacity-60'}>
                <div className="px-2 pt-2 text-[11px] uppercase tracking-wide text-[var(--faint)]">
                  {s.name}{!s.reachable && ' · could not reach'}
                </div>
                {s.reachable && s.models.map((m) => (
                  <ModelOptionRow
                    key={m.ref}
                    server={s}
                    model={m}
                    selected={m.ref === workerModel}
                    onPick={(ref, nodes) => void pick(ref, nodes)}
                  />
                ))}
              </div>
            ))}
          </div>
        </>
      )}
    </span>
  )
}
