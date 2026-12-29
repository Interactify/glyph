import { useState, useRef, useEffect, useMemo, useCallback, memo } from 'react'
import { renderingText } from '../lib/mediaWait'
import { useShallow } from 'zustand/react/shallow'
import { useSessionState, EMPTY_SLICE, dbTimeMs, type Message } from '../store/sessionState'
import { useClarify } from '../store/clarify'
import { ClarifyPrompt } from './ClarifyPrompt'
import { AreaPrompt } from './AreaPrompt'
import { useVerify } from '../store/verify'
import { useSettings } from '../store/settings'
import { useLlmQueue } from '../store/llmQueue'
import { useLivingPlan, livingPlanProgress } from '../store/livingPlan'
import { serverRows } from '../lib/modelServers'
import { useDelegations } from '../store/delegations'
import { useSessionFlags, useSessions } from '../store/sessions'
import { TypingIndicator } from './StatusBar'
import { Markdown } from './Markdown'
import { PlanCard } from './PlanCard'
import { Icon, type IconName } from './Icon'
import { ToolActionRow, fmtMs } from './ToolAction'
import { SpokeLine } from './ActionThread'
import { CopyBtn } from './CopyBtn'
import { liveThreadItem, mergeThread, toolActionFromThread, type ThreadItem } from '../lib/threadRows'
import { Card, Button, PixelGlyph } from './ui'
import { confirmAction } from '../store/confirm'
import { useToasts } from '../store/toasts'
import { fmtClock, fmtDuration } from '../lib/time'
import { api } from '../lib/api'
import { describeStep } from '../lib/describeStep'
import { noteParts } from '../lib/noteParts'
import { foldSecondOpinions, isSecondOpinion, secondOpinionLine, type LineTone } from '../lib/secondOpinion'
import { withoutStartedDelegateCalls } from '../lib/delegateCalls'
import { LANDING_GLYPH, STATUS_GLYPH } from '../lib/status'
import { useFlipped } from '../motion/useFlip'
import { Composer, type ComposerHandle, type SendFn } from './Composer'
import { ROW_PAGE, useTailWindow } from '../lib/useWindowedRows'
import { usePinToBottom } from '../lib/usePinToBottom'
import { useStayAtBottom } from '../lib/useStayAtBottom'
import { watchThread } from '../lib/threadPoll'
import { renderProbe } from '../lib/renderProbe'
import { foldWork, rowCount, type DisplayItem } from '../lib/workFold'
import { BurstLine, WorkLine } from './WorkLines'
import { RunningNow, playbookWords, subLabel, thoughtTail } from './RunningNow'
import { LiveFileWriteCard } from './FileWriteView'
import type { ParsedFileWrite } from '../lib/streamFileWrite'

export { fmtDuration } from '../lib/time'

// memo: every prop App hands it is a primitive or a stable handler (lib/useStableHandler), so an App
// render for anything else — a composer choice, the rail, another session's status — renders nothing
// here. What the pane shows it subscribes to itself, field by field.
export const ConversationPane = memo(function ConversationPane({
  sessionId,
  projectId,
  title,
  disabled,
  onSend,
  onStop,
  onExport,
  onEdit,
  onRegenerate,
  onBranch,
  category,
  onSetCategory,
}: {
  sessionId: string | null
  projectId: string | null
  title: string
  disabled: boolean
  onSend: SendFn
  onStop: () => void
  onExport: () => void
  onEdit: (m: Message, newText: string) => void
  onRegenerate: (m: Message) => void
  onBranch: (m: Message) => void
  category: string
  onSetCategory: (cat: string) => void
}) {
  // The fields shown, compared shallowly — not the slice, which changes on every token a sub-agent
  // streams, every context reading and every cockpit line, none of which is on this screen.
  const { messages, draft, reasoningDraft, streamingWrites, subagentStreamingWrites, subagentRecentWrites, running, model } = useSessionState(useShallow((s) => {
    const x = (sessionId ? s.slices[sessionId] : undefined) ?? EMPTY_SLICE
    return { messages: x.messages, draft: x.draft, reasoningDraft: x.reasoningDraft,
             streamingWrites: x.streamingWrites, subagentStreamingWrites: x.subagentStreamingWrites,
             subagentRecentWrites: x.subagentRecentWrites,
             running: x.running, model: x.model }
  }))
  const scrollerRef = useRef<HTMLDivElement>(null)
  const pendingBottom = useRef(true)  // force a jump-to-bottom on session open (vs. follow-only-if-near after)
  // A long session mounts its last page of rows, and the page before when the person scrolls up to
  // it (lib/useWindowedRows). Not before the open has landed at the bottom: until then the scroller
  // sits at the top, and the sentinel there would load every page of the session in turn.
  // A second opinion is shown ON the report it checked (lib/secondOpinion): its row and its note
  // leave the list, and the report carries its line. Derived from the rows, so a reopened session
  // folds exactly as a live one does.
  // And a `delegate` call is the sub-agent it started (lib/delegateCalls): one line, not two.
  const fold = useMemo(() => foldSecondOpinions(withoutStartedDelegateCalls(messages)), [messages])
  // What the list shows (lib/workFold): a turn's work is one line once an answer closed it, and a
  // run of tool calls is one line — windowed as items, so a folded turn is one row of the window.
  const items = useMemo(() => foldWork(fold.rows), [fold])
  const win = useTailWindow(items, itemKey, sessionId, {
    scrollerRef, canLoad: () => !pendingBottom.current,
  })
  // What is above the window, in messages — the window counts items, and a folded turn is one.
  const above = useMemo(() => items.slice(0, win.start).reduce((n, it) => n + rowCount(it), 0), [items, win.start])
  // Build the bubble list only when the messages (or run state / callbacks) actually change —
  // not on every keystroke or streaming tick — so typing and streaming stay snappy.
  const bubbles = useMemo(() => {
    const row = (m: Message) => (
      <Bubble m={m} running={running} onEdit={onEdit} onRegenerate={onRegenerate}
              onBranch={onBranch} sessionId={sessionId ?? undefined} reviews={fold.onReport[m.id]} />
    )
    return items.slice(win.start).map((it) => (
      <div key={it.key} data-row=""
           className={it.kind !== 'message' || it.m.role === 'tool' || it.m.role === 'subagent' ? 'g-cv-line' : 'g-cv-block'}>
        {it.kind === 'burst' ? <BurstLine b={it} renderRow={row} keepFileWrites />
          : it.kind === 'work' ? <WorkLine w={it} renderRow={row} />
          : row(it.m)}
      </div>
    ))
  }, [items, fold, win.start, running, onEdit, onRegenerate, onBranch, sessionId])
  const clarifies = useClarify((s) => s.pending)
  const verifyReport = useVerify((s) => s.report)
  const screenshots = useVerify((s) => s.screenshots)
  const changes = useVerify((s) => s.changes)
  const undoing = useVerify((s) => s.undoing)
  const undone = useVerify((s) => s.undone)
  const undoChanges = useVerify((s) => s.undo)
  const [showDiff, setShowDiff] = useState(false)
  const [showReport, setShowReport] = useState(false)
  const [showShots, setShowShots] = useState(true)
  const [lightbox, setLightbox] = useState<string | null>(null)
  const categories = useSettings((s) => s.settings.categories)
  // What this session's call held at the media gate waits for ("waiting — an image is rendering on
  // Primary"), or null when none is held.
  const settings = useSettings((s) => s.settings)
  const heldLine = useLlmQueue((s) => {
    const c = sessionId ? s.calls.find((x) => x.state === 'waiting_media' && x.session === sessionId) : undefined
    if (!c) return null
    const rows = serverRows(settings)
    return renderingText(c.kind, rows.find((x) => x.id === (c.server || rows[0].id))?.name ?? c.server ?? '')
  })
  // Its working directory only: the whole list changes whenever any session's status does.
  const workingDir = useSessions((s) => s.sessions.find((x) => x.id === sessionId)?.working_dir)
  const { planMode } = useSessionFlags(sessionId)
  const livingPlan = useLivingPlan((s) => (sessionId ? s.bySession[sessionId] : null))
  const startingPlan = useLivingPlan((s) => (sessionId ? Boolean(s.starting[sessionId]) : false))
  const bottomRef = useRef<HTMLDivElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  // Held at the bottom while the opened session's rows lay out, until the person scrolls up (V3).
  const pin = usePinToBottom(scrollerRef, listRef)
  // …and at the bottom when the strip or its drawer below takes height from the scroller.
  useStayAtBottom(scrollerRef)
  const composerRef = useRef<ComposerHandle>(null)
  // The sub-agent whose thread is open in the running-now strip's drawer. Found among ALL the
  // messages — not the window's rows, and not the folded ones: the point of the drawer is a
  // sub-agent whose row is far above the page, and a second opinion has no row of its own at all
  // (it sits folded on the answer it checks).
  const [openThread, setOpenThread] = useState<string | null>(null)
  useEffect(() => { setOpenThread(null) }, [sessionId])
  const threadOf = useMemo(() => (openThread
    ? messages.find((m) => m.role === 'subagent' && m.refId === openThread) : undefined), [messages, openThread])
  const toggleThread = useCallback((id: string) => {
    // Closing it gets one last read, as a sub-agent's row does: its thread is written when it ends.
    if (openThread) void useDelegations.getState().open(openThread)
    setOpenThread(openThread === id ? null : id)
  }, [openThread])
  const toNewest = useCallback(() => bottomRef.current?.scrollIntoView({ behavior: 'auto' }), [])

  useEffect(() => {
    // Verification cards and screenshots belong to one session — but this effect also runs when the
    // pane merely MOUNTS (entering chat from the project panel, Overview, Search, Settings), and
    // clearing then threw away a gallery the session's own read had just filled, with nothing to
    // re-read it. Only a real change of session throws anything away.
    useVerify.getState().enterSession(sessionId ?? '')
  }, [sessionId, workingDir])

  // Opening a session: jump to the latest message (the composer takes the keyboard itself).
  useEffect(() => {
    pendingBottom.current = true
    pin.release()
  }, [sessionId, pin])

  const liveMainWrites = useMemo(
    () => streamingWrites.filter((d): d is typeof d & { parsed: ParsedFileWrite } => d.parsed !== null),
    [streamingWrites],
  )
  // Active sub-agent file writes shown in the live frontier when that sub-agent's drawer isn't
  // already open, so you can watch files being written even when work is delegated.
  const liveSubagentWrites = useMemo(() => {
    if (!subagentStreamingWrites) return []
    const out: { did: string; label: string; key: string; file: ParsedFileWrite }[] = []
    for (const [did, drafts] of Object.entries(subagentStreamingWrites)) {
      if (!drafts?.length || did === openThread) continue
      const row = messages.find((m) => m.role === 'subagent' && m.refId === did)
      const label = row ? subLabel(row) : 'Sub-agent'
      for (const d of drafts) {
        if (d.parsed) out.push({ did, label, key: `${did}:${d.index}`, file: d.parsed })
      }
    }
    return out
  }, [subagentStreamingWrites, openThread, messages])

  // Recently written files from running sub-agents (whose drawer isn't open): shown as compact
  // 1-line expandable receipts right above the live streaming cards so a finished file smoothly
  // settles instead of disappearing without a trace.
  const recentSubagentWrites = useMemo(() => {
    if (!subagentRecentWrites) return []
    const out: { did: string; label: string; row: import('../store/sessionState').ActivityRow }[] = []
    for (const [did, rows] of Object.entries(subagentRecentWrites)) {
      if (!rows?.length || did === openThread) continue
      const subRow = messages.find((m) => m.role === 'subagent' && m.refId === did)
      if (subRow && subRow.status !== 'running' && subRow.status !== 'landing') continue
      const label = subRow ? subLabel(subRow) : 'Sub-agent'
      for (const r of rows) out.push({ did, label, row: r })
    }
    return out
  }, [subagentRecentWrites, openThread, messages])

  useEffect(() => {
    const el = scrollerRef.current
    if (!el) return
    if (pendingBottom.current) {
      if (messages.length === 0) return  // wait until the opened session's history has loaded
      bottomRef.current?.scrollIntoView({ behavior: 'auto' })  // always land at the bottom on open
      // …and stay there while the rows get their real heights: the jump above ran against their
      // contain-intrinsic-size estimates, and 400 rows laying out taller left the open ~1,770 px
      // above the newest message.
      pin.hold()
      pendingBottom.current = false
      return
    }
    // After that, only follow new output when already near the bottom (don't yank during scrollback).
    // Instant, not 'smooth' — smooth queues an animation per token, which piles up.
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 120
    if (nearBottom) bottomRef.current?.scrollIntoView({ behavior: 'auto' })
  }, [messages, draft, reasoningDraft, liveMainWrites, liveSubagentWrites, recentSubagentWrites, sessionId])


  return (
    // overflow-hidden: whatever the panes below the conversation add up to, they never spill past
    // <main> into the status bar or make the document scroll.
    <main className="flex-1 flex flex-col text-[var(--text)] min-w-0 min-h-0 overflow-hidden">
      <div className="px-4 py-2 eyebrow border-b border-[var(--border)] flex flex-wrap gap-y-1 justify-between items-center">
        <span className="truncate min-w-0 mr-2">{disabled ? 'No session selected' : title}</span>
        <span className="flex items-center gap-x-3 gap-y-1 normal-case shrink-0 flex-wrap">
          {!disabled && categories.length > 0 && (
            <select
              className="bg-[var(--panel)] border border-[var(--border-soft)] rounded px-1.5 py-0.5 text-[11px] text-[var(--muted)]"
              value={category}
              title="Model category for this session"
              onChange={(e) => onSetCategory(e.target.value)}
            >
              <option value="">standard</option>
              {categories.map((c) => (
                <option key={c.name} value={c.name}>
                  {c.name}
                </option>
              ))}
            </select>
          )}
          {model && (
            <span className="flex items-center gap-1 text-[var(--muted)]">
              <Icon name="skills" size={12} className="text-[var(--accent)]" /> {model}
            </span>
          )}
          {!disabled && (
            <button className="flex items-center gap-1 text-[var(--faint)] hover:text-[var(--text)]" title="Export to markdown" onClick={onExport}>
              <Icon name="export" size={13} /> export
            </button>
          )}
        </span>
      </div>

      {/* A floor: the panes below may squeeze it, never to the 32 px a running thread left it. */}
      <div ref={scrollerRef} data-conversation-scroll="" className="flex-1 min-h-[120px] overflow-y-auto p-4">
        {/* The content on the page colour, opaque (V4): the pixel field behind the shell shows in the
            scroller's gutters and below a short conversation, never through the text itself. This is
            also the element whose size the pin to the bottom watches. */}
        <div ref={listRef} data-conversation-list="" className="space-y-3 bg-[var(--bg)]">
        <PlanCard sessionId={sessionId} />
        {sessionId && messages.length === 0 && !running && (
          <ConversationHero onPick={(t) => composerRef.current?.fill(t)} />
        )}
        {win.hasOlder && (
          // Scrolling up to here loads the page above; the button is the same thing for a keyboard,
          // and for an engine without IntersectionObserver.
          <div ref={win.sentinelRef} data-older-sentinel="" className="flex justify-center gap-2 text-[11px] text-[var(--faint)]">
            <button type="button" onClick={win.loadOlder} className="hover:text-[var(--text)]">
              {above.toLocaleString('en')} earlier {above === 1 ? 'message' : 'messages'} — show more
            </button>
            {win.start > ROW_PAGE && (
              // Find-in-page searches only what is on the page; this puts the whole session there.
              <>
                <span aria-hidden="true">·</span>
                <button type="button" onClick={win.loadAll} className="hover:text-[var(--text)]"
                        title="Show every earlier message, so find-in-page (⌘F) reaches them">
                  show all
                </button>
              </>
            )}
          </div>
        )}
        {bubbles}
        {/* What is running, and for how long, is the strip above the composer (RunningNow) — not a
            "thinking…" line at the end of a list you may have scrolled away from. */}
        {reasoningDraft && <ReasoningPanel text={reasoningDraft} live />}
        {draft && <ThinkingBubble text={draft} />}
        {liveMainWrites.map((d) => (
          <LiveFileWriteCard key={`main-${d.index}-${d.id}`} file={d.parsed} />
        ))}
        {recentSubagentWrites.length > 0 && (
          <div data-subagent-write-receipts="" className="max-w-[760px] min-w-0 space-y-1">
            {recentSubagentWrites.map((w) => (
              <div key={`sub-r-${w.did}-${w.row.id}`} className="flex items-start gap-1.5 min-w-0">
                <button
                  type="button"
                  onClick={() => toggleThread(w.did)}
                  title={`Sub-agent: ${w.label} — click to open thread`}
                  className="mt-1 shrink-0 text-[11px] text-[var(--purple)] hover:brightness-125"
                  aria-label={`Open sub-agent ${w.label}`}
                >
                  ◆
                </button>
                <div className="min-w-0 flex-1">
                  <ToolActionRow
                    action={{
                      id: w.row.id, tool: w.row.tool, args: w.row.args, result: w.row.result,
                      status: w.row.status, summary: w.row.summary, ms: w.row.ms, at: w.row.at,
                      hasShot: w.row.hasShot, hasVideo: w.row.hasVideo,
                    }}
                    sessionId={sessionId ?? undefined}
                    className="min-w-0 text-xs text-[var(--muted)] break-words"
                  />
                </div>
              </div>
            ))}
          </div>
        )}
        {liveSubagentWrites.map((w) => (
          <LiveFileWriteCard
            key={`sub-${w.key}`}
            file={w.file}
            subagentLabel={w.label}
            onOpenSubagent={() => toggleThread(w.did)}
          />
        ))}
        <div ref={bottomRef} />
        </div>
      </div>

      {verifyReport && (
        // A verifier that ended without a verdict judged nothing: a warning, never "rejected".
        <Card tone={verifyReport.ok ? 'success' : verifyReport.incomplete ? 'warn' : 'danger'} className="mx-3 mb-2 p-2.5 text-sm">
          <button className="w-full flex items-center gap-2 text-left" onClick={() => setShowReport((v) => !v)}>
            <span className={`flex items-center gap-1.5 text-xs font-medium ${verifyReport.ok ? 'text-[var(--success)]' : verifyReport.incomplete ? 'text-[var(--warn)]' : 'text-[var(--danger)]'}`}>
              <Icon name={verifyReport.ok ? 'check' : 'alert'} size={13} />
              {verifyReport.ok ? 'Verified (independent check)' : verifyReport.incomplete ? 'Verification could not complete' : 'Verification: rejected'}
            </span>
            <span className="flex-1 truncate text-[11px] text-[var(--faint)]">
              {verifyReport.report.split('\n').slice(1).join(' ').trim() || 'click for details'}
            </span>
            <span className="text-xs text-[var(--faint)] shrink-0">{showReport ? '▾' : '▸'}</span>
          </button>
          {showReport && (
            <pre className="mt-2 whitespace-pre-wrap text-xs text-[var(--muted)] max-h-72 overflow-y-auto">{verifyReport.report}</pre>
          )}
        </Card>
      )}

      {screenshots.length > 0 && (
        <Card className="mx-3 mb-2 p-2.5">
          <button className="text-xs text-[var(--muted)] hover:text-[var(--text)] flex items-center gap-1.5 mb-1.5" onClick={() => setShowShots((v) => !v)}>
            <Icon name="camera" size={13} /> Browser screenshots ({screenshots.length}) {showShots ? '▾' : '▸'}
          </button>
          {showShots && (
            <div className="flex gap-2 overflow-x-auto">
              {screenshots.map((s, i) => (
                <button key={i} type="button" title={s.caption} className="shrink-0" onClick={() => setLightbox(s.src)}>
                  {/* Lazy: a session with 228 shots pulled 60.8 MB of full-size PNGs the moment
                      it opened, all of them off-screen behind a collapsed card. */}
                  <img src={s.src} alt={s.caption} loading="lazy" decoding="async" className="h-28 rounded border border-[var(--border)] hover:border-[var(--accent)]" />
                </button>
              ))}
            </div>
          )}
        </Card>
      )}

      {planMode && (
        <Card tone="info" className="mx-3 mb-2 p-2.5 text-xs text-[var(--muted)] flex items-center gap-1.5">
          <Icon name="list" size={13} /> Plan mode: read-only — the agent drafts a lightweight milestone plan and waits for your approval before building.
        </Card>
      )}

      {sessionId && livingPlan && !livingPlan.approved && livingPlan.milestones.length > 0 && !running && (
        <Card tone="info" data-testid="living-plan-approval-card" className="mx-3 mb-2 p-3 text-xs space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0">
              <div className="font-medium text-[var(--text)]">
                Plan ready — {livingPlan.milestones.length} milestone{livingPlan.milestones.length === 1 ? '' : 's'}
                {livingPlanProgress(livingPlan).tasksTotal > 0
                  ? ` (${livingPlanProgress(livingPlan).tasksTotal} tasks in Milestone 1)`
                  : ''}
              </div>
              {livingPlan.goal && (
                <div className="text-[11px] text-[var(--muted)] truncate mt-0.5">{livingPlan.goal}</div>
              )}
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <Button
                variant="primary"
                disabled={startingPlan}
                onClick={() => void useLivingPlan.getState().start(sessionId)}
              >
                {startingPlan ? 'Starting…' : 'Approve & start'}
              </Button>
            </div>
          </div>
          <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--muted)] cursor-pointer select-none">
            <input
              type="checkbox"
              className="w-3.5 h-3.5"
              checked={Boolean(livingPlan.pause_between_milestones)}
              onChange={() => void useLivingPlan.getState().togglePause(sessionId)}
            />
            Pause after each milestone
          </label>
        </Card>
      )}

      {undone && (
        <Card tone="success" className="mx-3 mb-2 p-2.5 text-xs text-[var(--success)] flex items-center gap-1.5">
          <Icon name="refresh" size={13} /> Changes reverted — working directory restored.
        </Card>
      )}

      {changes && !undone && (
        <Card className="mx-3 mb-2 p-2.5 text-sm">
          <div className="flex items-center justify-between">
            <button className="text-xs text-[var(--muted)] hover:text-[var(--text)] flex items-center gap-1.5" onClick={() => setShowDiff((v) => !v)}>
              <Icon name="edit" size={12} /> {changes.files.length} file(s) changed {showDiff ? '▾' : '▸'}
            </button>
            {changes.can_undo ? (
              <Button
                variant="danger"
                disabled={undoing}
                title="Restore the working directory to before the task (git reset --hard + clean)"
                onClick={async () => {
                  if (sessionId && (await confirmAction({
                    title: 'Revert changes?',
                    body: 'The working directory will be restored to before the task (git reset --hard + clean).',
                    confirmLabel: 'Revert changes',
                    danger: true,
                  }))) {
                    const r = await undoChanges(sessionId)
                    if (!r.ok) useToasts.getState().push(r.error || 'Could not revert', 'error')
                  }
                }}
              >
                <Icon name="x" size={12} /> {undoing ? 'Reverting…' : 'Revert changes'}
              </Button>
            ) : (
              <span className="text-[10px] text-[var(--faint)]" title="Working directory was not clean (committed) at task start">revert unavailable</span>
            )}
          </div>
          {showDiff && (
            <pre className="mt-2 whitespace-pre-wrap text-[11px] text-[var(--muted)] max-h-72 overflow-y-auto bg-[var(--rail)] rounded px-2 py-1">{changes.diff || changes.files.map((f) => `${f.status} ${f.path}`).join('\n')}{changes.truncated ? '\n… (diff truncated)' : ''}</pre>
          )}
        </Card>
      )}

      {/* Clarify questions are answered here in the main window (roomy, multi-line). Approvals /
          sudo passwords / escalations still live in the right rail. */}
      {clarifies.map((c) => (
        <div key={c.id} className="mx-3 mb-2">
          {c.questions && c.questions.length > 0
            ? <AreaPrompt id={c.id} area={c.area ?? ''} intro={c.intro ?? ''} questions={c.questions} canSkip={!!c.can_skip} />
            : <ClarifyPrompt id={c.id} question={c.question} options={c.options} multi={c.multi} />}
        </div>
      ))}

      {/* What is working now, and for how long — one row each, gone when idle. */}
      <RunningNow sessionId={sessionId} heldLine={heldLine} openId={threadOf ? openThread : null}
                  onToggle={toggleThread} onMain={toNewest}>
        {threadOf && <SubagentThread key={openThread} m={threadOf} sessionId={sessionId ?? undefined} />}
      </RunningNow>

      <Composer
        ref={composerRef}
        sessionId={sessionId}
        projectId={projectId}
        disabled={disabled}
        running={running}
        clarifying={clarifies.length > 0}
        onSend={onSend}
        onStop={onStop}
      />

      {lightbox && (
        <div
          className="fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-6 cursor-zoom-out"
          onClick={() => setLightbox(null)}
        >
          <img src={lightbox} alt="screenshot" className="g-glitch-in max-w-full max-h-full border border-[var(--border-soft)]" />
        </div>
      )}
    </main>
  )
})

const EXAMPLE_PROMPTS: { icon: IconName; text: string }[] = [
  { icon: 'search', text: 'Review this project and suggest improvements' },
  { icon: 'edit', text: 'Find and fix the bug in …' },
  { icon: 'check', text: 'Write tests for …' },
  { icon: 'skills', text: 'Explain what the code in … does' },
]

// Shown in an empty (but selected) session instead of a blank pane — a warm starting point
// with one-tap example prompts that fill the composer.
function ConversationHero({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="flex flex-col items-center justify-center gap-4 px-6 py-16 text-center">
      <PixelGlyph size={28} />
      <div>
        <div className="text-base font-medium text-[var(--text)]">What shall we work on?</div>
        <div className="mt-1 max-w-sm text-xs text-[var(--faint)]">
          Describe a task — Glyph works locally, checks its own work, and comes back with something done.
        </div>
      </div>
      <div className="flex max-w-md flex-wrap justify-center gap-2">
        {EXAMPLE_PROMPTS.map((p) => (
          <button
            key={p.text}
            type="button"
            onClick={() => onPick(p.text)}
            className="g-press inline-flex items-center gap-1.5 border border-[var(--border-soft)] bg-transparent px-3 py-1.5 text-xs text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--text)]"
          >
            <Icon name={p.icon} size={13} className="text-[var(--faint)]" /> {p.text}
          </button>
        ))}
      </div>
    </div>
  )
}


function ReasoningPanel({ text, live, defaultExpanded }: {
  text: string; live?: boolean; defaultExpanded?: boolean
}) {
  // A finished answer's reasoning opens EXPANDED by default (`defaultExpanded ?? !live`).
  // Intermediate turn reasoning flushed before a tool call stays compact (collapsed) in
  // chronological order so every turn's thinking remains reachable without drowning the steps.
  const [expanded, setExpanded] = useState(defaultExpanded ?? !live)
  const lines = text.split('\n')
  // While streaming: a short rolling window (last 3 lines) so the thread doesn't jump around.
  const body = expanded ? text : live ? lines.slice(-3).join('\n') : ''
  return (
    <div className="max-w-[80%] text-xs select-none">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        aria-expanded={expanded}
        className="w-full text-left eyebrow hover:text-[var(--muted)] flex items-center gap-1"
      >
        <span className="shrink-0">{expanded ? '▾' : '▸'}</span>
        <Icon name="skills" size={11} /> Reasoning
        {live ? (
          <span className="glyph-shimmer normal-case tracking-normal">thinking…</span>
        ) : (
          <span className="normal-case tracking-normal opacity-60">
            ({lines.length} line{lines.length === 1 ? '' : 's'} · click to {expanded ? 'collapse' : 'read'})
          </span>
        )}
      </button>
      {body && (
        <div
          className={`prose-face mt-1 pl-2 border-l-2 border-[var(--border-soft)] whitespace-pre-wrap ${
            expanded ? 'max-h-72 overflow-y-auto' : ''
          } ${live ? 'glyph-shimmer' : 'opacity-60'}`}
        >
          {body}
          {live && !expanded && <span aria-hidden="true" className="g-cursor" />}
        </div>
      )}
    </div>
  )
}

/** The reply while it streams: the prose as it arrives, ending in the g-cursor block. The draft is
 *  one block of text, so the cursor is always on the last one — and the class is static: a token
 *  changes the text in front of it, never the cursor. */
export function ThinkingBubble({ text }: { text: string }) {
  return (
    <div className="prose-face max-w-[70ch] min-w-0 text-[15px] leading-[1.7] whitespace-pre-wrap break-words">
      <span>{text}</span><span className="g-cursor" aria-hidden="true" />
    </div>
  )
}

function ActionBtn({ icon, title, onClick }: { icon: IconName; title: string; onClick: () => void }) {
  return (
    <button className="text-[var(--faint)] hover:text-[var(--text)]" title={title} aria-label={title} onClick={onClick}>
      <Icon name={icon} size={13} />
    </button>
  )
}

// Memoized: a message bubble (esp. the Markdown ones) is expensive, and the composer's input
// state lives in the parent — without memo, every keystroke re-rendered every bubble. Props are
// referentially stable per message (m, running, and the App-level callbacks), so this skips the
// whole list on each keystroke / streaming tick.
/** One row of a sub-agent's own thread, rendered the way the conversation renders its own. */
function ThreadRow({ row, sessionId }: { row: ThreadItem; sessionId?: string }) {
  if (row.kind === 'message') {
    const role = row.role === 'thought' ? 'thought' : row.role === 'note' ? 'note' : 'assistant'
    // The report keeps its own block rather than an assistant bubble: a sub-agent's answer is not
    // something you edit, regenerate or branch from, and those actions ride along with that role.
    if (role === 'assistant') {
      return (
        // Rendered the way the conversation renders its own reply: the thinking in its own bounded,
        // foldable panel ABOVE the answer, and the answer as Markdown. As raw pre-wrap text the
        // verifier's report kept its leading blank lines and literal `##`/`**`, and 236k characters
        // of thinking ran on below it as a 60,000px block (Waine, 26/9).
        <div className="g-cv-block py-1 my-1 px-2 rounded space-y-1" style={{ background: 'var(--bg)', color: 'var(--text)' }}>
          {row.reasoning && <ReasoningPanel text={row.reasoning} />}
          <div className="min-w-0 break-words overflow-hidden"><Markdown>{row.content || ''}</Markdown></div>
        </div>
      )
    }
    return (
      <div className="g-cv-block my-1">
        <Bubble
          m={{ id: row.id || '', role, content: row.content || '', at: dbTimeMs(row.at || undefined) }}
          running={false} onEdit={NOOP} onRegenerate={NOOP} onBranch={NOOP}
        />
      </div>
    )
  }
  return (
    <div className="g-cv-line my-1">
      <ThreadTool row={row} sessionId={row.session_id || sessionId} />
      {/* A screenshot a sub-agent took is reachable ONLY through here. */}
      {row.has_screenshot === 1 && row.id && row.session_id && (
        <a className="ml-6 text-[10px]" href={api.screenshotUrl(row.session_id, row.id)}
           target="_blank" rel="noreferrer" style={{ color: 'var(--accent)' }}>view screenshot</a>
      )}
    </div>
  )
}

/** A thread's tool row. The action is built once per row object: a thread is re-fetched every few
 *  seconds while it is open, and rebuilding it on every render re-parsed every result each time. */
function ThreadTool({ row, sessionId }: { row: ThreadItem; sessionId?: string }) {
  const action = useMemo(() => toolActionFromThread(row), [row])
  return <ToolActionRow action={action} sessionId={sessionId} />
}

const NOOP = () => {}
const itemKey = (it: DisplayItem) => it.key

/** How long a working sub-agent has been at it, counted in whole seconds from when it started — a
 *  stepped readout, one render a second, for the (at most one) row that is running. */
function Elapsed({ since }: { since: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])
  const s = Math.max(0, Math.floor((now - since) / 1000))
  return (
    <span data-elapsed="" className="sys shrink-0" style={{ color: 'var(--faint)' }}>
      {s < 1 ? '0s' : fmtDuration(s * 1000)}
    </span>
  )
}

// A working sub-agent leads with the artboard's purple ◆; once it settles, the same glyphs a tool
// call uses (lib/status) — ✓ only for done.
const SUBAGENT_RUNNING = { glyph: '\u25c6', label: 'running', cls: 'text-[var(--purple)]' }

function SubagentRow({ m, sessionId }: { m: Message; sessionId?: string }) {
  // Folded until you open it — the working one too. It used to open itself while it ran, but once
  // the folded line kept up with what the sub-agent was doing (the step it is on, what it is
  // thinking) the open view became the detail you ask for, not the default: an open thread fills
  // the conversation with a transcript the line already summarises. You open it; you close it.
  const [open, setOpen] = useState(false)
  // What it is doing right now, for a folded row — which is how every row starts. Without it all
  // that is left is the word "working…", unchanged for the 112 minutes one real task took. That is
  // not a run that looks alive.
  const current = useSessionState((st) =>
    (open || m.status !== 'running' || !sessionId || !m.refId)
      ? undefined : st.slices[sessionId]?.subagentNow?.[m.refId])
  // The step it is on, looked up only when that is what it is doing.
  const currentStep = useSessionState((st) => {
    if (!current || current.kind !== 'step' || !sessionId) return undefined
    return st.slices[sessionId]?.activity.find((r) => r.id === current.stepId)
  })
  const failed = m.status === 'error'
  const running = m.status === 'running'
  const stopped = m.status === 'stopped'
  const flipped = useFlipped(m.status)
  const landing = m.status === 'landing'
  const mark = running ? SUBAGENT_RUNNING : landing ? LANDING_GLYPH
    : STATUS_GLYPH[(m.status ?? 'done') as keyof typeof STATUS_GLYPH] ?? STATUS_GLYPH.done
  // Closing a row you were watching gets one last fetch on the way out: the thread is written when
  // the sub-agent finishes, and without it the report of the one you were watching is the only one
  // you never have. (The running-now drawer does the same when it closes.)
  const wasOpen = useRef(false)
  useEffect(() => {
    if (open) wasOpen.current = true
    if (!open && wasOpen.current && m.refId) {
      wasOpen.current = false
      void useDelegations.getState().open(m.refId)
    }
  }, [open, m.refId])
  // The line the Terminal Night artboard draws: glyph, the playbook it runs under (only when the
  // server named one — nothing stands in for a missing one), the task, and while it works the scan
  // band, what it is doing now and how long it has been at it.
  return (
    <div className="max-w-[760px] min-w-0">
      <button
        className={`g-row w-full flex items-center gap-2.5 px-2 py-1 text-[12px] text-left border min-w-0 hover:bg-[var(--panel)] ${
          running ? 'g-scan border-[var(--border-soft)]' : 'border-[var(--border)]'} ${flipped && failed ? 'g-fail' : ''}`}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <span data-status-glyph="" role="img" aria-label={mark.label}
              className={`shrink-0 ${mark.cls} ${flipped && m.status === 'done' ? 'g-done' : ''}`}>
          {mark.glyph}
        </span>
        {playbookWords(m) && <span data-playbook="" className="shrink-0 text-[var(--purple)]">{playbookWords(m)}</span>}
        <span className="flex-1 truncate min-w-0 text-[var(--muted)]">{m.content}</span>
        {/* The branch it worked on in a concurrent turn: where its work is if it did not land. */}
        {m.branch && (
          <span data-testid="subagent-branch" className="font-mono text-[10px] truncate shrink-0"
                style={{ color: 'var(--faint)', maxWidth: '30%' }} title="The branch this sub-agent worked on">
            {m.branch}
          </span>
        )}
        {/* What it is doing THIS MOMENT. Keyed on the change of state — a new step, or a new
            stretch of thinking — so each one REMOUNTS and slides in (g-arrive). Thinking text then
            updates in place and shimmers: re-animating on every token is noise, not life. */}
        {current ? (
          <span key={`${current.kind}-${current.seq}`} data-now={`${current.kind}-${current.seq}`}
                className="g-arrive truncate min-w-0" style={{ color: 'var(--faint)', maxWidth: '55%' }}>
            {current.kind === 'step' ? (
              <>
                <span style={{ color: currentStep?.status === 'error' ? 'var(--danger)' : 'var(--accent-2)' }}>
                  {currentStep ? describeStep(currentStep) : 'starting a step\u2026'}
                </span>
                {currentStep?.status === 'running' && (
                  <span className="g-blink inline-block ml-1.5 w-1.5 h-1.5 align-middle bg-[var(--accent)]" />
                )}
              </>
            ) : current.kind === 'writing' ? (
              <>
                <span style={{ color: 'var(--accent-2)' }}>{current.text}</span>
                <span className="g-blink inline-block ml-1.5 w-1.5 h-1.5 align-middle bg-[var(--accent)]" />
              </>
            ) : (
              <span className="glyph-shimmer">thinking · {thoughtTail(current.text)}</span>
            )}
          </span>
        ) : (
          <span className="shrink-0" style={{ color: 'var(--faint)' }}>
            {stopped ? `stopped${m.ms != null ? ` \u00b7 ${fmtDuration(m.ms)}` : ''}`
              : landing ? 'waiting to land'
              : m.ms != null ? fmtDuration(m.ms) : running ? 'working\u2026' : ''}
          </span>
        )}
        {/* When it started is the row's own time; a row rebuilt from history without one claims none. */}
        {running && m.at != null && <Elapsed since={m.at} />}
      </button>
      {open && (
        <SubagentThread m={m} sessionId={sessionId}
                        className="px-3 pb-2 max-h-[65vh] overflow-y-auto border border-t-0 border-[var(--border)]" />
      )}
    </div>
  )
}

/** One sub-agent's whole thread: its report, every step it took, and — while it works — what it is
 *  saying and thinking. Mounted means shown: the folded row in the conversation renders it when
 *  opened, and the running-now strip's drawer renders it for any sub-agent, even one whose row is far
 *  above the window of rows on the page. One implementation, so the two views cannot drift. */
export function SubagentThread({ m, sessionId, className = '' }: { m: Message; sessionId?: string; className?: string }) {
  const fetched = useDelegations((st) => (m.refId ? st.openEvents[m.refId] : undefined))
  const readError = useDelegations((st) => (m.refId ? st.openError[m.refId] : undefined))
  // Tool events are persisted when a run ENDS, so a sub-agent that is still working has nothing in
  // the database — the drill-in answered "Nothing was recorded for this one" for exactly the case
  // this feature exists for. The live activity rows are already tagged with the delegation.
  const liveAll = useSessionState((st) => (sessionId ? st.slices[sessionId]?.activity : undefined))
  // What it is saying and thinking right now, kept per sub-agent because during a plan run every
  // token is one sub-agent's and the conversation's own draft is deliberately empty.
  const liveDraft = useSessionState((st) =>
    (sessionId && m.refId ? st.slices[sessionId]?.subagentDraft?.[m.refId] : undefined))
  const liveReasoning = useSessionState((st) =>
    (sessionId && m.refId ? st.slices[sessionId]?.subagentReasoning?.[m.refId] : undefined))
  const liveWritesRaw = useSessionState((st) =>
    (sessionId && m.refId ? st.slices[sessionId]?.subagentStreamingWrites?.[m.refId] : undefined))
  const liveWrites = useMemo(
    () => (liveWritesRaw || []).filter((d): d is typeof d & { parsed: ParsedFileWrite } => d.parsed !== null),
    [liveWritesRaw],
  )
  const running = m.status === 'running'
  const events = useMemo(() => {
    // What the server has written, and after it what this tab saw live that is not written yet —
    // merged on the tool-call id both copies carry. The server's rows are the only copy of the
    // REPORT; the live rows carry each step's command and whole result, so a working sub-agent's
    // steps open too. undefined stays undefined while nothing is known (see mergeThread).
    const live = (liveAll || []).filter((r) => r.delegation_id === m.refId)
      .map((r) => liveThreadItem(r, running))
    return mergeThread(fetched as ThreadItem[] | undefined, live)
  }, [liveAll, fetched, m.refId, running])
  // The report rides on the row as soon as the sub-agent finishes, and is written into its thread a
  // moment later: shown once, from the thread, when the thread says the same thing.
  // A second opinion's note counts when it says it word for word: that note IS its report, stamped
  // with its row, and would be shown twice in its own thread otherwise. Any other sub-agent's notes
  // are not its report, as before.
  const review = isSecondOpinion(m)
  const reportInThread = useMemo(() => {
    const said = (m.summary || '').trim()
    if (!said || !events) return false
    return events.some((r) => r.kind === 'message' && r.role !== 'thought' && (review || r.role !== 'note')
      && (r.content || '').trim() === said)
  }, [events, m.summary, review])
  // Read while shown — one reader per sub-agent however many views show it (lib/threadPoll).
  useEffect(() => (m.refId ? watchThread(m.refId, running) : undefined), [running, m.refId])
  return (
    <div data-subagent-thread="" className={`text-[11px] ${className}`} style={{ color: 'var(--muted)' }}>
      {/* What it reported, carried on the row itself. For 8 delegations in a real database this
          is the only record that exists — no steps, no messages — and the panel used to answer
          "Nothing was recorded for this one." with the report sitting right there. */}
      {m.summary && !reportInThread && (
        <div className="py-1 my-1 px-2 rounded min-w-0 break-words overflow-hidden"
             style={{ background: 'var(--bg)', color: 'var(--text)' }}><Markdown reading>{m.summary}</Markdown></div>
      )}
      {readError ? (
        <div className="py-1" style={{ color: 'var(--danger)' }}>
          This sub-agent's thread could not be read \u2014 {readError}.
          <button className="ml-2 underline"
                  onClick={() => { if (m.refId) void useDelegations.getState().open(m.refId) }}>
            try again
          </button>
        </div>
      ) : events === undefined ? (
        <div className="py-1">Opening…</div>
      ) : events.length === 0 ? (
        // Only once the server has answered, and answered empty. The report a sub-agent left on
        // its own row is shown above regardless — 8 real delegations have a report and no steps.
        <div className="py-1">{m.summary ? '' : 'Nothing was recorded for this one.'}</div>
      ) : null}
      {/* The SAME renderer the conversation uses: every icon, the ssh host, the browser action, the
          arguments and the whole result behind an expander, thoughts as markdown. Keyed by the
          step's own id: the list grows, and merges the server's rows with live ones, and a
          position-keyed row handed an opened step's state to whichever step moved into it. */}
      {events?.map((ev, i) => <ThreadRow key={ev.id ? `${ev.kind ?? 'tool'}-${ev.id}` : `i${i}`} row={ev} sessionId={sessionId} />)}
      <SpokeLine delegationId={m.refId} running={running} sessionId={sessionId} />
      {liveReasoning && <ReasoningPanel text={liveReasoning} live />}
      {liveDraft && <ThinkingBubble text={liveDraft} />}
      {liveWrites.map((d) => (
        <div key={`sw-${d.index}-${d.id}`} className="my-1.5">
          <LiveFileWriteCard file={d.parsed} />
        </div>
      ))}
      {running && !liveDraft && !liveReasoning && liveWrites.length === 0 && <TypingIndicator />}
    </div>
  )
}

const LINE_LOOK: Record<LineTone, { icon: IconName; cls: string }> = {
  checking: { icon: 'hourglass', cls: 'text-[var(--muted)]' },
  pass: { icon: 'check', cls: 'text-[var(--success)]' },
  warn: { icon: 'alert', cls: 'text-[var(--warn)]' },
  neutral: { icon: 'book', cls: 'text-[var(--muted)]' },
  fail: { icon: 'x', cls: 'text-[var(--danger)]' },
  stopped: { icon: 'stop', cls: 'text-[var(--faint)]' },
}

/** A second opinion, as one line on the report it checked: "checking…" while it runs, then what the
 *  record says — its verdict, or that it failed or was stopped and why. The warning about its own
 *  citations sits under the line in plain sight; the review and its thread open from it. */
function SecondOpinionLine({ m, sessionId }: { m: Message; sessionId?: string }) {
  const [open, setOpen] = useState(false)
  const line = secondOpinionLine(m)
  const look = LINE_LOOK[line.tone]
  const checking = line.tone === 'checking'
  return (
    <div data-second-opinion={line.tone} className="max-w-[760px] min-w-0 text-[12px]">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} title={m.content}
              className="flex items-center gap-1.5 min-w-0 max-w-full text-left hover:text-[var(--text)]">
        <Icon name={look.icon} size={12} className={`shrink-0 ${look.cls}`} />
        <span className={`${look.cls} ${checking ? 'glyph-shimmer' : ''} truncate min-w-0`}>{line.text}</span>
        {line.label && <span className="sys shrink-0 text-[10px] text-[var(--faint)]">· {line.label}</span>}
        {checking && m.at != null && <Elapsed since={m.at} />}
        <span aria-hidden="true" className="shrink-0 text-[var(--faint)]">{open ? '\u25be' : '\u25b8'}</span>
      </button>
      {line.warning && (
        <div data-second-opinion-warning="" className="mt-1 pl-[18px] text-[11px] leading-[1.5] text-[var(--warn)] whitespace-pre-wrap break-words">
          {line.warning}
        </div>
      )}
      {open && (
        <div className="mt-1.5 pl-[18px] flex flex-col gap-1.5">
          {line.body && (
            <div className="text-[var(--muted)] leading-[1.5] whitespace-pre-wrap break-words">{line.body}</div>
          )}
          {/* Its own thread: every step it took, the way any sub-agent's opens. */}
          <SubagentRow m={m} sessionId={sessionId} />
        </div>
      )}
    </div>
  )
}

/** A note Glyph adds under an answer ("Citations", a run summary, a notice): one quiet line — its
 *  kind and its first line — that opens to the whole text. As bordered cards, three of them under a
 *  long report buried the report's own ending (9/10, direction A). The label is read off the text the
 *  server wrote (lib/noteParts); nothing is dropped, only folded. */
function NoteLine({ m }: { m: Message }) {
  const [open, setOpen] = useState(false)
  const { label, body } = noteParts('note', m.content)
  const first = body.split('\n', 1)[0]
  return (
    <div data-note="" className="max-w-[760px] min-w-0 text-[12px]">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}
              className="flex items-center gap-1.5 min-w-0 max-w-full text-left text-[var(--faint)] hover:text-[var(--text)]">
        <span aria-hidden="true" className="shrink-0">{open ? '\u25be' : '\u25b8'}</span>
        <span className="eyebrow shrink-0">{label}</span>
        <span aria-hidden="true" className="shrink-0">·</span>
        <span className="truncate min-w-0">{first}</span>
        {m.at != null && <span className="sys shrink-0 text-[10px]">{fmtClock(m.at)}</span>}
      </button>
      {open && (
        <div className="mt-1 pl-[18px] text-[var(--muted)] leading-[1.5] whitespace-pre-wrap break-words">{body}</div>
      )}
    </div>
  )
}

/** The conversation's own tool row: the same action view every surface uses. */
/** Programs the run started that are still running after it (backend glyph/leftovers.py). A game
 *  the agent launched through Wine outlived its run and a restart for two hours, and Steam then
 *  refused the person's own launch (26/9). Nothing is stopped without this answer: something the
 *  run started for you to use is yours to keep. */
function LeftRunningCard({ m, sessionId }: { m: Message; sessionId?: string }) {
  const [busy, setBusy] = useState(false)
  const procs = m.procs || []
  const state = m.leftState || 'open'
  const answer = async (action: 'stop' | 'keep') => {
    if (!sessionId || !m.refId) return
    setBusy(true)
    try {
      const r = await api.answerLeftRunning(sessionId, m.refId, action)
      if (!r.ok) useToasts.getState().push(r.error || 'Could not answer', 'error')
    } catch {
      useToasts.getState().push('Could not reach Glyph to answer', 'error')
    } finally {
      setBusy(false)
    }
  }
  const res = m.leftResult
  const outcome = state === 'kept' ? 'Left running.'
    : state === 'stopped' && res ? [
        res.stopped.length ? `Stopped ${res.stopped.length}.` : '',
        res.gone.length ? `${res.gone.length} had already ended.` : '',
        res.kept.length ? `${res.kept.length} left alone — that pid now belongs to another program.` : '',
        res.failed.length ? `${res.failed.length} would not stop (pid ${res.failed.join(', ')}).` : '',
      ].filter(Boolean).join(' ')
    : state === 'stopped' ? 'Stopped.' : ''
  return (
    <Card className="p-2.5 text-[13px]" data-testid="left-running">
      <div className="flex items-center gap-2 text-[11px] mb-1" style={{ color: 'var(--muted)' }}>
        <Icon name="activity" size={12} />
        <span>Still running from this run</span>
        {m.at != null && <span className="ml-auto" style={{ color: 'var(--faint)' }}>{fmtClock(m.at)}</span>}
      </div>
      <ul className="mb-2">
        {procs.map((p) => (
          <li key={p.pid} className="flex gap-2">
            <span style={{ color: 'var(--text)' }}>{p.name}</span>
            <span style={{ color: 'var(--faint)' }}>pid {p.pid}</span>
          </li>
        ))}
      </ul>
      {state === 'open' ? (
        <div className="flex gap-2">
          <Button variant="danger" disabled={busy} onClick={() => answer('stop')}>
            Stop {procs.length === 1 ? 'it' : 'them'}
          </Button>
          <Button variant="ghost" disabled={busy} onClick={() => answer('keep')}>Leave running</Button>
        </div>
      ) : (
        <div style={{ color: 'var(--muted)' }}>{outcome}</div>
      )}
    </Card>
  )
}

function BubbleTool({ m, sessionId }: { m: Message; sessionId?: string }) {
  const action = useMemo(() => ({
    // a tool row is never `landing` (only a plan task's sub-agent is)
    id: m.refId, tool: m.tool || '', args: m.args, result: m.result,
    status: (m.status === 'landing' ? 'running' : m.status ?? 'done'),
    summary: m.summary, ms: m.ms, at: m.at, url: m.url, hasShot: m.hasShot, hasVideo: m.hasVideo, progress: m.progress,
    waiting: m.waiting,
  }), [m])
  return <ToolActionRow action={action} sessionId={sessionId} />
}

export const Bubble = memo(function Bubble({
  m,
  running,
  onEdit,
  onRegenerate,
  onBranch,
  sessionId,
  reviews,
}: {
  m: Message
  running: boolean
  sessionId?: string
  /** assistant: the second opinions that checked this report (lib/secondOpinion), shown under it */
  reviews?: Message[]
  onEdit: (m: Message, newText: string) => void
  onRegenerate: (m: Message) => void
  onBranch: (m: Message) => void
}) {
  renderProbe('row', m.id)  // counted by the render-count harness; nothing in the app
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(m.content)
  // A message that arrives while you watch slides in (g-arrive); history read back from the server
  // does not replay it — decided once, at mount, so the class never changes afterwards.
  const [fresh] = useState(() => m.at != null && Date.now() - m.at < 5000)

  if (m.role === 'tool') {
    return <BubbleTool m={m} sessionId={sessionId} />
  }

  if (m.role === 'subagent' && isSecondOpinion(m)) {
    // A second opinion with no report to sit on (lib/secondOpinion): the same line, where it ran.
    return <SecondOpinionLine m={m} sessionId={sessionId} />
  }

  if (m.role === 'subagent') {
    // One finished sub-agent: what it did, how long it took, and a way in. The transcript stays
    // behind the click — the main thread carrying all of it is what made 95 sub-agents unreadable.
    return <SubagentRow m={m} sessionId={sessionId} />
  }

  if (m.role === 'left_running') {
    return <LeftRunningCard m={m} sessionId={sessionId} />
  }

  if (m.role === 'lead') {
    // The coordinator, not a system notice. Left-aligned and full width like something said rather
    // than centred like something logged — the chat already carries 2,582 raw thoughts, and this is
    // the one line you are meant to read.
    const halted = !!m.halt
    return (
      <div
        className="rounded-md px-3 py-2 text-[13px] leading-relaxed border-l-2"
        style={{
          background: halted ? 'var(--danger-bg)' : 'var(--accent-soft)',
          borderColor: halted ? 'var(--danger)' : 'var(--accent-2)',
          color: 'var(--text)',
        }}
      >
        <div className="flex items-center gap-2 text-[11px] mb-1" style={{ color: 'var(--muted)' }}>
          <Icon name={halted ? 'alert' : 'activity'} size={12} />
          <span>{halted ? 'Stopped the run' : 'Project lead'}</span>
          {m.task && <span className="truncate" style={{ color: 'var(--faint)' }}>· {m.task}</span>}
          {m.at != null && <span className="ml-auto" style={{ color: 'var(--faint)' }}>{fmtClock(m.at)}</span>}
        </div>
        {m.content}
      </div>
    )
  }

  if (m.role === 'note') return <NoteLine m={m} />

  if (m.role === 'learned') {
    // A compact bordered card with an eyebrow saying what kind of note it is — the label is read
    // off the text the server wrote.
    const { label, body } = noteParts(m.role, m.content)
    return (
      <div className="max-w-[760px] min-w-0 border border-[var(--border)] px-3 py-2.5 flex flex-col gap-1.5 text-xs">
        <div className="flex items-center gap-2 min-w-0">
          <span className="eyebrow truncate">{label}</span>
          {m.at != null && <span className="sys ml-auto shrink-0 text-[10px] text-[var(--faint)]">{fmtClock(m.at)}</span>}
        </div>
        <span className={`${m.role === 'learned' ? 'text-[var(--accent-2)]' : 'text-[var(--muted)]'} leading-[1.5] whitespace-pre-wrap break-words`}>{body}</span>
      </div>
    )
  }

  if (m.role === 'thought') {
    // Narration and per-turn reasoning between steps: kept chronologically right above the step
    // they led to, and folded away into the work line once the answer lands (lib/workFold).
    return (
      <div data-thought="" className="space-y-1">
        {m.reasoning && <ReasoningPanel text={m.reasoning} defaultExpanded={false} />}
        {m.content && (
          <div className="prose-face max-w-[70ch] pl-2.5 border-l border-[var(--border-soft)] text-[13px] text-[var(--muted)]">
            <Markdown>{m.content}</Markdown>
          </div>
        )}
      </div>
    )
  }

  if (m.role === 'error') {
    return <div className="max-w-[80%] min-w-0 bg-[var(--danger-btn)] text-[var(--danger)] rounded-lg px-3 py-2 text-sm whitespace-pre-wrap break-words">{m.content}</div>
  }

  if (m.role === 'user') {
    return (
      <div className="group ml-auto max-w-[620px] min-w-0 flex flex-col items-end">
        {editing ? (
          <div className="w-full">
            <textarea
              className="w-full rounded-lg bg-[var(--panel)] border border-[var(--border-soft)] px-3 py-2 text-sm"
              rows={3}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
            />
            <div className="flex gap-2 mt-1 justify-end">
              <button className="text-xs rounded bg-[var(--accent)] text-[var(--on-accent)] px-3 py-1" onClick={() => { setEditing(false); onEdit(m, draft) }}>
                Save &amp; re-run
              </button>
              <button className="text-xs text-[var(--faint)]" onClick={() => { setEditing(false); setDraft(m.content) }}>
                Cancel
              </button>
            </div>
          </div>
        ) : (
          <div className="flex flex-col items-end gap-1 min-w-0">
            {m.attachments && m.attachments.length > 0 && (
              <div className="flex flex-wrap gap-1 justify-end">
                {m.attachments.map((a, i) => (
                  <span key={i} className="flex items-center gap-1 rounded-lg border border-[var(--border-soft)] bg-[var(--panel)] px-1.5 py-0.5 text-[11px] text-[var(--muted)] max-w-[200px]">
                    <Icon name={a.kind === 'image' ? 'camera' : 'file'} size={11} />
                    <span className="truncate">{a.name}</span>
                  </span>
                ))}
              </div>
            )}
            {m.content && (
              <div data-user-message=""
                   className={`prose-face bg-[var(--panel)] border border-[var(--border-soft)] px-3.5 py-3 text-[15px] leading-[1.6] whitespace-pre-wrap break-words min-w-0 ${fresh ? 'g-arrive' : ''}`}>
                <span aria-hidden="true" className="text-[var(--accent)] mr-2">›</span><span>{m.content}</span>
              </div>
            )}
          </div>
        )}
        {!editing && m.at != null && <div className="text-[10px] text-[var(--faint)] mt-0.5">{fmtClock(m.at)}</div>}
        {!editing && !running && (
          <div className="flex gap-2 mt-1 opacity-0 group-hover:opacity-100">
            <ActionBtn icon="edit" title="Edit & re-run" onClick={() => { setDraft(m.content); setEditing(true) }} />
            <CopyBtn text={m.content} />
            <ActionBtn icon="branch" title="Branch from here" onClick={() => onBranch(m)} />
          </div>
        )}
      </div>
    )
  }

  // assistant
  return (
    <div className="group max-w-[760px] min-w-0 space-y-1">
      {m.reasoning && <ReasoningPanel text={m.reasoning} />}
      {/* Prose, not a bubble — the artboard's reply sits on the page like terminal output. */}
      <div className="min-w-0 break-words overflow-hidden text-sm"><Markdown reading>{m.content}</Markdown></div>
      {reviews?.map((r) => <SecondOpinionLine key={r.id} m={r} sessionId={sessionId} />)}
      {!running && (
        <div className="flex gap-2 mt-1 items-center text-[var(--faint)]">
          {m.at != null && <span className="text-[10px]">{fmtClock(m.at)}</span>}
          {m.ms != null && <span className="text-[10px]">{fmtMs(m.ms)}</span>}
          <span className="flex gap-2 opacity-0 group-hover:opacity-100">
            <ActionBtn icon="refresh" title="Regenerate" onClick={() => onRegenerate(m)} />
            <CopyBtn text={m.content} />
            <ActionBtn icon="branch" title="Branch from here" onClick={() => onBranch(m)} />
          </span>
        </div>
      )}
    </div>
  )
})
