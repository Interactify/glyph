import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { StaleServerNotice } from './components/StaleServerNotice'
import { ProjectSidebar, type View } from './components/ProjectSidebar'
import { ConversationPane } from './components/ConversationPane'
import type { SendFn } from './components/Composer'
import { EmptyState } from './components/EmptyState'
import { Icon } from './components/Icon'
import { Button, Card, PixelGlyph } from './components/ui'
import { confirmAction } from './store/confirm'
import { ActivityRail } from './components/ActivityRail'
import { VariablesPanel } from './components/VariablesPanel'
import type { ProjectTab } from './components/ProjectPanel'
import { lazyPanel } from './components/LazyPanel'
import { QueuePanel } from './components/QueuePanel'
import { ActivityPanel } from './components/ActivityPanel'
import { InboxPanel } from './components/InboxPanel'
import { OverviewPanel } from './components/OverviewPanel'
import { McpPanel } from './components/McpPanel'
import { NewProjectFlow } from './components/NewProjectFlow'
import { useBlueprint } from './store/blueprint'
import { useLivingPlan } from './store/livingPlan'
import { useScope } from './store/scope'
import { SessionTabs, type SessionTab } from './components/SessionTabs'
import { ChangesPanel } from './components/ChangesPanel'
import { CommandPalette } from './components/CommandPalette'
import { StatusBar } from './components/StatusBar'
import { RailToggle, useRailShortcut } from './components/RailToggle'
import { isWide, useRail, useRailAutoOpen } from './store/rail'
import { useSourceControl } from './store/sourceControl'
import { paletteRegistry } from './lib/paletteRegistry'
import type { Command, PaletteAction } from './lib/commands'
import { Toasts } from './components/Toasts'
import { ConfirmDialog } from './components/ConfirmDialog'
import { NewChatDialog } from './components/NewChatDialog'
import { useOpenChats } from './store/openChats'
import { useApprovals, pendingFromEvent } from './store/approvals'
import { useClarify } from './store/clarify'
import { useBlocked } from './store/blocked'
import { useConflicts } from './store/conflicts'
import { usePasswords } from './store/passwords'
import { useQueue } from './store/queue'
import { useLlmQueue } from './store/llmQueue'
import { useSettings } from './store/settings'
import { useModelStatus } from './store/modelStatus'
import { useSessionState, type Message } from './store/sessionState'
import { connect, type Connection } from './lib/ws'
import { createServerEventBatcher } from './lib/serverEvents'
import { useStableHandler } from './lib/useStableHandler'
import { api, NO_PROJECT_ID } from './lib/api'
import * as deepLink from './lib/deepLink'
import { useToasts } from './store/toasts'
import * as presence from './lib/presence'
import * as pwa from './lib/pwa'
import { createJoiner } from './lib/joinSession'
import { SetupCard } from './components/SetupCard'
import { useProjects } from './store/projects'
import { dbRowFor } from './store/resolveDbId'
import { sendInto } from './lib/sendMessage'
import { useSessionFlags, useSessionModel, useSessions } from './store/sessions'
import { categoryCommand, effortsForModel, runModelCommand, useChatModels } from './lib/sessionModel'
import { useKnowledge } from './store/knowledge'
import { slugify } from './lib/slug'
import { parseSkillCommand } from './lib/skillCommand'
import { parseOnOff, parseSlash, parseThink, SLASH_COMMANDS } from './lib/slash'
import { effortLevelsFor } from './lib/effort'
import { useChoices, useComposer, useFollowVerifyDefault } from './store/composer'
import { useInbox } from './store/inbox'
import { useProcesses } from './store/processes'
import { useVerify } from './store/verify'
import { useGlobalStats } from './store/globalStats'
import { useAuth } from './store/auth'
import { LoginPage } from './components/LoginPage'
import { TopBar } from './components/TopBar'
import { useMotion } from './motion/useMotion'
import { useAppliedTheme } from './themes/useTheme'
import { PixelField } from './motion/PixelField'

// One join per session at a time, for the life of the page (lib/joinSession.ts).
const joinSession = createJoiner({
  api,
  store: {
    beginJoin: (sid) => useSessionState.getState().beginJoin(sid),
    join: (sid, j) => useSessionState.getState().join(sid, j),
    cancelJoin: (sid) => useSessionState.getState().cancelJoin(sid),
    rehydrate: (sid, items) => useSessionState.getState().rehydrate(sid, items),
  },
})

// The panels that are never the first screen load on first open (redesign A3 Task 2): each is its
// own chunk behind a Suspense skeleton (components/LazyPanel), and every call site below is unchanged.
const KnowledgePanel = lazyPanel(() => import('./components/KnowledgePanel').then((m) => m.KnowledgePanel))
const CronPanel = lazyPanel(() => import('./components/CronPanel').then((m) => m.CronPanel))
const SettingsPanel = lazyPanel(() => import('./components/SettingsPanel').then((m) => m.SettingsPanel))
const ProjectPanel = lazyPanel(() => import('./components/ProjectPanel').then((m) => m.ProjectPanel))
const SearchPanel = lazyPanel(() => import('./components/SearchPanel').then((m) => m.SearchPanel))
const DonePanel = lazyPanel(() => import('./components/DonePanel').then((m) => m.DonePanel))
const ProcessPanel = lazyPanel(() => import('./components/ProcessPanel').then((m) => m.ProcessPanel))
const ReposPanel = lazyPanel(() => import('./components/ReposPanel').then((m) => m.ReposPanel))
// The session's Plan tab: lightweight Living Plan (rolling-wave milestones & tasks).
const LivingPlanPanel = lazyPanel(() => import('./components/LivingPlanPanel').then((m) => m.LivingPlanPanel))

export default function App() {
  // Once, at the top: <html data-motion> follows the OS reduced-motion preference (and the Settings
  // choice), and motion.css and the pixel field read it from there.
  useMotion()
  // Same idea for the theme: <html data-theme> follows Settings' `ui_theme` on load and live on
  // every change (Task 5) — the Appearance section's swatches call setField and this applies it.
  useAppliedTheme()
  const conn = useRef<Connection | null>(null)
  const pendingSession = useRef<string | null>(null)
  const [view, setView] = useState<View>('chat')
  const [sessionTab, setSessionTab] = useState<SessionTab>('chat')
  // Held here rather than inside ProjectPanel so the palette can land on a project TAB (Components,
  // Improve, …) instead of dropping the person on Overview to hunt for it.
  const [projectTab, setProjectTab] = useState<ProjectTab>('parts')
  const [connected, setConnected] = useState(true)
  const [stopped, setStopped] = useState(false)
  const [drawerOpen, setDrawerOpen] = useState(false)
  // The right rail is hidden until asked for, on every width (store/rail.ts): the top bar's toggle,
  // ⌘K and ⌘. / Ctrl . open it, and a prompt it holds (approval, password, escalation) opens it by
  // itself — once per prompt, so closing it again is respected until the next one.
  const railOpen = useRail((s) => s.open)
  const setRailOpen = useRail((s) => s.setOpen)
  useRailAutoOpen()
  useRailShortcut()
  // ⌘K reads the verify default whether or not the composer has been on screen (store/composer.ts).
  useFollowVerifyDefault()
  // The rail's own links (View all, a queued session) closed the phone DRAWER, and only the drawer:
  // at md+ the rail was a column that stayed put. Kept that way — on a desktop, following a link out
  // of the rail does not also put the rail away.
  const closeRailDrawer = () => {
    if (!isWide()) setRailOpen(false)
  }
  // What ⌘K can DO, beside where it can go (lib/paletteRegistry.ts): the session on screen's pin,
  // rename and delete, what the source-control item holds, deleting the project, the rail, and the
  // composer's switches. Built with useMemo on exactly what it reads, so the palette opens without
  // rebuilding anything and a re-render of App for any other reason reuses the same list.
  const scRepos = useSourceControl((s) => s.repos)
  // The status bar's "Review changes" opens the Changes tab of the chat view.
  const scReviewAt = useSourceControl((s) => s.reviewAt)
  useEffect(() => {
    if (!scReviewAt) return
    setSessionTab('changes')
    setView('chat')
  }, [scReviewAt])
  const selectedSessionId = useSessions((s) => s.selectedId)
  const selectedPinned = useSessions((s) => Boolean(s.sessions.find((x) => x.id === s.selectedId)?.pinned))
  const selectedProjectId = useProjects((s) => s.selectedId)
  // The session on screen's own choices: ⌘K acts on that session, never another.
  const { effort: tEffort, verify: tVerify, deepResearch: tDeepResearch, depth: tDepth } = useChoices(selectedSessionId)
  const { autoApprove: tAutoApprove, planMode: tPlanMode } = useSessionFlags(selectedSessionId)
  const tModel = useSessionModel(selectedSessionId)
  const chatModels = useChatModels((s) => s.listing)
  // ⌘K lists the models before the composer's picker was ever opened.
  useEffect(() => { if (selectedSessionId) void useChatModels.getState().load() }, [selectedSessionId])
  // Rename is the sidebar row's own inline editor; on a phone the sidebar is a drawer, so it is
  // shown first.
  const renameSession = useCallback((id: string) => {
    setDrawerOpen(true)
    useSessions.getState().startRename(id)
  }, [])
  // Only a chat with a row in the sidebar can be renamed there (a done one has none).
  const selectedListed = useOpenChats((s) => s.chats.some((c) => c.id === selectedSessionId))
  const paletteProjects = useProjects((s) => s.projects)
  // A project's page, from ⌘K or the Overview: the way in for a project with no open chat.
  const openProject = useCallback((pid: string, tab?: ProjectTab) => {
    useProjects.getState().select(pid)
    if (tab) setProjectTab(tab)
    setView('project')
    setDrawerOpen(false)
  }, [])
  const paletteActions = useMemo<PaletteAction[]>(() => paletteRegistry({
    session: selectedSessionId ? { id: selectedSessionId, pinned: selectedPinned, listed: selectedListed } : null,
    projectId: selectedProjectId,
    scRepos,
    toggles: {
      effort: tEffort, autoApprove: tAutoApprove, planMode: tPlanMode, verify: tVerify, deepResearch: tDeepResearch,
      depth: tDepth,
    },
    onRenameSession: renameSession,
    model: { current: tModel, listing: chatModels },
    projects: paletteProjects,
    onOpenProject: openProject,
  }), [tModel, chatModels, selectedSessionId, selectedPinned, selectedListed, selectedProjectId, scRepos, tEffort, tAutoApprove, tPlanMode, tVerify,
    tDeepResearch, tDepth, renameSession, paletteProjects, openProject])
  // Stable, so the memoised palette is not re-rendered by App re-rendering.
  const goToPlace = useCallback((c: Command) => {
    if (c.target.projectTab) setProjectTab(c.target.projectTab)
    if (c.target.sessionTab) setSessionTab(c.target.sessionTab)
    setView(c.target.view)
  }, [])
  const modelStatusState = useModelStatus((s) => s.status)

  const refetchModelStatus = () => {
    useModelStatus.getState().refresh()
  }

  const projectId = useProjects((s) => s.selectedId)
  const projects = useProjects((s) => s.projects)
  const sessionId = useSessions((s) => s.selectedId)
  // Only what App shows of the session on screen: subscribing to the whole list re-rendered the
  // shell whenever ANY session changed status.
  const currentTitle = useSessions((s) => s.sessions.find((x) => x.id === s.selectedId)?.title ?? '')
  const currentCategory = useSessions((s) => s.sessions.find((x) => x.id === s.selectedId)?.category ?? '')

  const needsLogin = useAuth((s) => s.needsLogin)

  // one-time: load projects/settings/queue + open the live event stream
  useEffect(() => {
    useAuth.getState().checkStatus()
    // A push notification (or a reload) opens on ?project=&session=. Select the project BEFORE load():
    // load keeps an existing selection, and the project effect below then opens `pendingSession`.
    // A project that no longer exists falls back to the first one, so a stale link opens the app.
    // Back from GitHub's app setup (Repos › Connect GitHub): open Repos and say how it went.
    const back = deepLink.githubReturn(window.location.search)
    if (back) {
      setView('repos')
      useToasts.getState().push(deepLink.githubReturnMessage(back), back.kind === 'connected' ? 'success' : 'error')
      deepLink.clearGithubReturn()
    }
    const dl = deepLink.read(window.location.search)
    if (dl.projectId && dl.sessionId) {
      pendingSession.current = dl.sessionId
      useProjects.getState().select(dl.projectId)
    }
    useProjects.getState().load().then(() => {
      const { projects: list, selectedId } = useProjects.getState()
      // The hidden No-project project is never in the list, and its chats' links are good.
      if (dl.projectId && dl.projectId !== NO_PROJECT_ID && !list.some((p) => p.id === dl.projectId)) {
        pendingSession.current = null
        if (selectedId === dl.projectId && list[0]) useProjects.getState().select(list[0].id)
      }
    })
    void pwa.register()
    const stopPresence = presence.start(
      () => useSessions.getState().selectedId,
      api.postPresence,
      (cb) => useSessions.subscribe((st, prev) => { if (st.selectedId !== prev.selectedId) cb() }),
    )
    useSettings.getState().load()
    useGlobalStats.getState().load()
    useQueue.getState().load()
    useLlmQueue.getState().load()
    useInbox.getState().load()
    useProcesses.getState().load()
    useModelStatus.getState().refresh()
    // Desktop only: on a phone the prompt would fire on every load; there it is asked for from Settings.
    if (['localhost', '127.0.0.1', '::1', '[::1]'].includes(window.location.hostname)
      && typeof Notification !== 'undefined' && Notification.permission === 'default') {
      Notification.requestPermission().catch(() => {})
    }
    // The socket feeds the stores through one batcher (lib/serverEvents.ts): a frame's events land
    // in one update, and anything that needs the person lands at once.
    const events = createServerEventBatcher()
    let wasDown = false
    conn.current = connect(events.push, (up) => {
      setConnected(up)
      // The open list only ever changes by events (open_chat_added/removed), so a gap loses them:
      // read it again. Not on the first connect — the sidebar has just read it.
      if (up && wasDown) useOpenChats.getState().load().catch(() => { /* keep the list it had */ })
      wasDown = !up
      // Back after a gap: everything that only ever arrives as an event was missed while the line
      // was down. The decision cards are read again — one taken back during the gap stayed on
      // screen, and answering it marked a task nobody was waiting on done.
      const sid = useSessions.getState().selectedId
      if (up && sid) {
        joinSession(sid)   // what the run said while the line was down is in its tail, or written
        useBlocked.getState().sync(sid, () => useSessions.getState().selectedId === sid)
        const conflictsAt = useConflicts.getState().mark()
        api.getPending(sid).then(({ pending }) => {
          if (useSessions.getState().selectedId === sid) useConflicts.getState().apply(sid, pending, conflictsAt)
        }).catch(() => {})
        useBlueprint.getState().load(sid)
        useLivingPlan.getState().load(sid)
      }
    })
    return () => {
      conn.current?.close()
      events.dispose()
      stopPresence()
    }
  }, [])

  // while the model isn't ready, keep re-checking: the endpoint may come up (or the
  // model finish loading) after Glyph started, and the banner must clear by itself.
  useEffect(() => {
    if (modelStatusState.ready) return
    const t = setInterval(() => useModelStatus.getState().refresh(), 15000)
    return () => clearInterval(t)
  }, [modelStatusState.ready])

  // when the project changes: load sessions, then select pending-or-first
  useEffect(() => {
    if (!projectId) return
    useKnowledge.getState().load(projectId)
    ;(async () => {
      await useSessions.getState().load(projectId)
      // A newer project change owns pendingSession, the list and the selection now; this run is stale.
      if (useProjects.getState().selectedId !== projectId) return
      const list = useSessions.getState().sessions
      const pend = pendingSession.current
      pendingSession.current = null
      const target = pend && list.some((s) => s.id === pend) ? pend : (list[0]?.id ?? null)
      useSessions.getState().select(target as string)
    })()
  }, [projectId])

  // The address bar names the session on screen, so a reload or a notification tap lands on it.
  useEffect(() => {
    if (projectId && sessionId) deepLink.write(projectId, sessionId)
  }, [projectId, sessionId])

  // when the session changes: load its history once (never resets other sessions)
  useEffect(() => {
    useApprovals.getState().clear()
    useClarify.getState().clear()
    usePasswords.getState().clear()
    useBlocked.getState().clear()
    useConflicts.getState().clear()
    // The fifth prompt store, cleared beside the other four (final review I3). It used to be cleared
    // only by the chat pane's mount, so a switch made from the sidebar's project list (pane not
    // mounted) kept the old session's "Verification rejected": the new row showed ◆, the rail badged
    // it, and its card's buttons resolved the OLD session's escalation. `enterSession` also claims
    // the store for the new id, so the pane mounting later keeps what is read below.
    useVerify.getState().enterSession(sessionId ?? '')
    if (sessionId) {
      useBlueprint.getState().load(sessionId)
      useLivingPlan.getState().load(sessionId)
      useScope.getState().load(sessionId)
      // No setView('chat') here. The selected session also changes as a SIDE EFFECT of switching
      // project (the effect above picks one so the chat is ready), and forcing the view from here
      // overrode the navigation the click had already made — opening a project showed the project
      // for one frame and then bounced into a session. Every deliberate way into a session
      // navigates for itself: the sidebar's session click and new-session button, QueueMini,
      // `openSession`, `openConversation`, `onBranch`.
      // `setSessionTab` stays: whichever session you land on, start on its Chat tab rather than
      // inheriting the Plan tab from the last one.
      setSessionTab('chat')
      const sid = sessionId
      // Joined, not just read: a session opened mid-run — a reload, another computer, the phone —
      // also needs what the run said since its last write, and the socket events that arrive while
      // this read is in flight are held so none is shown twice or skipped (store: applyJoin).
      joinSession(sid)
      // Screenshots are per-session and come from their own read: the timeline carries only the
      // main run's tool rows now, and on a real session every one of the 228 screenshots was taken
      // by a sub-agent — rebuilding from the timeline emptied the gallery on every reopen.
      api.listScreenshots(sid).then((shots) => {
        // One round trip: written after a switch, it would claim the store for the session left.
        if (useSessions.getState().selectedId !== sid) return
        useVerify.getState().setScreenshots(
          sid, shots.map((s) => ({ src: api.screenshotUrl(sid, s.id), caption: s.summary || '' })),
        )
      }).catch(() => {})
      // Re-show any prompt still awaiting an answer (clarify/blocked/approval/password/plan/verify) —
      // a refresh must never make a prompt vanish while the run keeps waiting for the user.
      const cardsAt = useBlocked.getState().mark()
      const conflictsAt = useConflicts.getState().mark()
      api.getPending(sid).then(({ pending }) => {
        // The read is one round trip; the person may have switched session in it. Written anyway,
        // one session's questions landed on another's screen — and two trees share task ids.
        if (useSessions.getState().selectedId !== sid) return
        // The decision cards as the server has them, minus any the run took back while it was read.
        useBlocked.getState().apply(sid, pending, cardsAt)
        useConflicts.getState().apply(sid, pending, conflictsAt)
        for (const e of pending) {
          if (e.type === 'approval_requested' || e.type === 'app_access_requested') {
            const card = pendingFromEvent(e)
            if (card) useApprovals.getState().add(card)
          }
          else if (e.type === 'password_requested') usePasswords.getState().add({ id: e.id, prompt: e.prompt })
          else if (e.type === 'clarify_requested') useClarify.getState().add({ id: e.id, question: e.question, options: e.options ?? [], multi: e.multi ?? false, area: e.area, intro: e.intro, can_skip: e.can_skip, questions: e.questions })
          else if (e.type === 'verify_escalation') useVerify.getState().addEscalation({ id: e.id, feedback: e.feedback, incomplete: e.incomplete })
        }
      }).catch(() => {})
      // Computer use: which app THIS conversation operates right now, as the server has it — so a
      // refresh never shows a stale `● operating` line, nor misses a live one. The event that set it
      // is live-only and is never replayed from the history.
      api.computerStatus().then((st) => {
        if (useSessions.getState().selectedId !== sid) return
        const mine = (st.operating ?? []).find((o) => o.session_id === sid)
        useSessionState.getState().setOperating(sid, mine?.app ?? '')
      }).catch(() => {})
      const status = useSessions.getState().sessions.find((s) => s.id === sessionId)?.status
      if (status === 'running') useSessionState.getState().markRunningIf(sessionId, true)
    }
  }, [sessionId])

  // Safe from any caller at any time (the dialog's async callbacks hold an old render's closure, so
  // the CURRENT selection is read from the store, never from `projectId`).
  const openSession = async (pid: string, sid: string) => {
    setView('chat')
    if (pid !== useProjects.getState().selectedId) {
      pendingSession.current = sid
      useProjects.getState().select(pid)
    } else {
      // Same project: the session may be newer than the list in the store.
      // A failed refresh must not leave an existing chat unopened, and a project switch during the
      // load means this chat is no longer the one wanted.
      try { await useSessions.getState().load(pid) } catch { /* keep going: the session exists */ }
      if (useProjects.getState().selectedId !== pid) return
      useSessions.getState().select(sid)
    }
  }

  // The New chat dialog can be opened from the phone drawer's own icon; landing on the chat closes it.
  const openSessionAndCloseDrawer = (pid: string, sid: string) => {
    void openSession(pid, sid)
    setDrawerOpen(false)
  }

  const openConversation = async (sid: string) => {
    if (projectId) await useSessions.getState().load(projectId)
    useSessions.getState().select(sid)
    setView('chat')
  }

  const exportMarkdown = useStableHandler(() => {
    if (!sessionId) return
    const md = useSessionState
      .getState()
      .get(sessionId)
      .messages.map((m) =>
        m.role === 'user' ? `**You:** ${m.content}` : m.role === 'assistant' ? `**Glyph:** ${m.content}` : '',
      )
      .filter(Boolean)
      .join('\n\n')
    const blob = new Blob([`# ${currentTitle}\n\n${md}\n`], { type: 'text/markdown' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${currentTitle || 'session'}.md`
    a.click()
    URL.revokeObjectURL(a.href)
  })

  // Every handler the conversation is handed is stable (lib/useStableHandler): the pane and its rows
  // are memoised, and a fresh closure per App render re-rendered all of them for nothing.
  //
  // A stable handler runs the LATEST closure, so the session it acts on is read when it is CALLED.
  // Anything that awaits first and acts after (edit, regenerate, branch) takes the session id at its
  // start and passes it on — to `sendTo`, never to `onSend`, which would read the session open when
  // the network answered (A3 final review I1: an edit made in A was sent into B after a switch).
  const sendTo: (sid: string, ...args: Parameters<SendFn>) => void = useStableHandler((sid: string, text: string, effort = '', deepResearch = false, depth = 'grundig', verify = true, attachments?: { id: string; name: string; kind: string }[]): void => {
    // Only treat it as a slash-command if the first word is a KNOWN command — so a pasted path
    // like /opt/… or /Users/… is sent as a normal message, not read as an unknown command.
    const cmd = parseSlash(text)
    // `/research <question>` is the deep-research chip plus Send in one line: the question goes down
    // this same path with deep research on, attachments and all.
    if (cmd?.name === 'research') {
      if (!cmd.rest) return useSessionState.getState().addNote(sid, 'Usage: /research <question>')
      return sendTo(sid, cmd.rest, effort, true, depth, verify, attachments)
    }
    // (Attachments never combine with any other slash-command; skip that path when files are present.)
    if (!attachments?.length && cmd) return handleSlashCommand(text, sid)
    useSessionState.getState().addUserMessage(sid, text, attachments?.map((a) => ({ name: a.name, kind: a.kind })))
    void sendInto(sid, text, { effort, deepResearch, depth, verify,
                               attachments: attachments?.map((a) => a.id) })
  })

  // The composer's Send: into the session on screen at the moment it is pressed.
  const onSend: SendFn = useStableHandler((text: string, effort?: string, deepResearch?: boolean, depth?: string, verify?: boolean, attachments?: { id: string; name: string; kind: string }[]): void => {
    if (sessionId) sendTo(sessionId, text, effort, deepResearch, depth, verify, attachments)
  })

  const handleSlashCommand = (text: string, sid: string) => {
    const { name: cmd, rest } = parseSlash(text) ?? { name: '', rest: '' }
    const note = (t: string) => useSessionState.getState().addNote(sid, t)
    if (cmd === 'compress') {
      api.compressSession(sid)
      note('Compressing context…')
    } else if (cmd === 'model') {
      void runModelCommand(sid, rest).then((t) => { if (t) note(t) })
    } else if (cmd === 'category') {
      const names = useSettings.getState().settings.categories.map((c) => c.name).filter(Boolean)
      const own = !!useSessions.getState().sessions.find((x) => x.id === sid)?.model
      const r = categoryCommand(rest, names, own)
      if (r.set !== undefined) {
        api.setSessionCategory(sid, r.set)
        useSessions.getState().setCategory(sid, r.set)
      }
      note(r.note)
    } else if (cmd === 'help') {
      note(`Commands: ${SLASH_COMMANDS.map((c) => `/${c.name}${c.args ? ` ${c.args}` : ''}`).join(' · ')}`)
    } else if (cmd === 'think') {
      // The composer's switches: the same store functions their pills and ⌘K entries call.
      const sessModel = useSessions.getState().sessions.find((s) => s.id === sid)?.model ?? ''
      const listing = useChatModels.getState().listing
      const adv = effortsForModel(listing, sessModel || listing?.follow?.ref)
      const opts = effortLevelsFor(adv.length ? adv : useSettings.getState().settings.effort_options)
      const level = parseThink(rest, opts)
      if (level === null) return note(`Usage: /think <level> — inherit, ${opts.join(', ')}`)
      useComposer.getState().setEffort(sid, level)
    } else if (cmd === 'approve-all' || cmd === 'plan-mode' || cmd === 'verify') {
      const on = parseOnOff(rest)
      if (on === null) return note(`Usage: /${cmd} on|off`)
      const c = useComposer.getState()
      if (cmd === 'approve-all') void c.setAutoApprove(sid, on)
      else if (cmd === 'plan-mode') void c.setPlanMode(sid, on)
      else c.setVerify(sid, on)
    } else if (cmd === 'skill') {
      const slugs = useKnowledge.getState().skills.filter((s) => s.enabled).map((s) => slugify(s.name))
      const parsed = parseSkillCommand(text, slugs)
      if (parsed.kind === 'list') {
        note(slugs.length ? `Skills: ${slugs.map((s) => '/skill ' + s).join(' · ')}` : 'No skills available')
      } else if (parsed.kind === 'unknown') {
        note(`Unknown skill: ${parsed.slug}. Available: ${slugs.join(', ')}`)
      } else if (parsed.kind === 'usage') {
        note(`Usage: /skill ${parsed.slug} <task>`)
      } else {
        useSessionState.getState().addUserMessage(sid, parsed.task)
        api.enqueueTask(sid, parsed.task, '', false, 'grundig', true, parsed.slug)
      }
    } else {
      note(`Unknown command: /${cmd} — try /help`)
    }
  }

  const resolveDbId = async (sid: string, m: Message): Promise<string | undefined> => {
    const rows = await api.getMessages(sid)
    return dbRowFor(rows, useSessionState.getState().get(sid).messages, m.id)
  }

  // Each of these awaits the network before it acts: the session is the one it STARTED in.
  const onEdit = useStableHandler(async (m: Message, newText: string) => {
    const sid = sessionId
    if (!sid || !newText.trim()) return
    const dbId = await resolveDbId(sid, m)
    if (dbId) await api.truncate(sid, dbId)
    useSessionState.getState().truncateFrom(sid, m.id)
    sendTo(sid, newText.trim())
  })

  const onRegenerate = useStableHandler(async (m: Message) => {
    const sid = sessionId
    if (!sid) return
    const msgs = useSessionState.getState().get(sid).messages
    const idx = msgs.findIndex((x) => x.id === m.id)
    let prevUserIdx = -1
    for (let i = idx - 1; i >= 0; i--) if (msgs[i].role === 'user') { prevUserIdx = i; break }
    if (prevUserIdx < 0) return
    const dbId = await resolveDbId(sid, m)
    if (dbId) await api.truncate(sid, dbId)
    if (prevUserIdx + 1 < msgs.length) useSessionState.getState().truncateFrom(sid, msgs[prevUserIdx + 1].id)
    api.enqueueTask(sid, msgs[prevUserIdx].content)
  })

  const onBranch = useStableHandler(async (m: Message) => {
    const sid = sessionId
    if (!sid || !projectId) return
    const dbId = await resolveDbId(sid, m)
    if (!dbId) return
    const { id } = await api.branch(sid, dbId)
    await useSessions.getState().load(projectId)
    useSessions.getState().select(id)
    setView('chat')
  })

  const onSetCategory = useStableHandler((cat: string) => {
    if (!sessionId) return
    api.setSessionCategory(sessionId, cat)
    useSessions.getState().setCategory(sessionId, cat)
  })

  const onStop = useStableHandler(() => { if (sessionId) api.stopSession(sessionId) })

  const onQuit = useStableHandler(async () => {
    const ok = await confirmAction({
      title: 'Quit Glyph?',
      body: 'This stops the local Glyph server and any active runs. You can reopen it any time from the Glyph app or terminal.',
      confirmLabel: 'Quit Glyph',
      danger: true,
    })
    if (!ok) return
    try {
      const res = await api.shutdown()
      if (res?.ok) {
        conn.current?.close()
        setStopped(true)
      }
    } catch {
      // Server may have already closed the connection as it exited.
      conn.current?.close()
      setStopped(true)
    }
  })

  if (needsLogin) return <LoginPage />
  if (stopped) {
    return (
      <main className="h-full flex items-center justify-center bg-[var(--bg)] text-[var(--text)] px-4">
        <Card className="max-w-sm w-full p-6 text-center space-y-4">
          <div className="flex justify-center">
            <PixelGlyph size={28} />
          </div>
          <div className="space-y-1">
            <h1 className="text-base font-bold text-[var(--text)]">Glyph has stopped</h1>
            <p className="text-xs text-[var(--muted)]">
              The local server shut down cleanly. You can close this window or tab.
            </p>
          </div>
          <div className="flex justify-center">
            <Button variant="subtle" onClick={() => window.location.reload()}>
              <Icon name="refresh" size={13} /> Reconnect
            </Button>
          </div>
        </Card>
      </main>
    )
  }

  return (
    <>
      {/* The field behind the shell (spec §2): one canvas, fixed, under everything. The shell sits one
          layer up (relative z-[1]) — a fixed element paints ABOVE unpositioned blocks otherwise — and
          its chrome is translucent so the field reads through it. */}
      <PixelField style={{ zIndex: 0 }} />
      {/* overflow-hidden: the window is the app's box, and every pane scrolls inside itself — the
          document scrolling hid the top bar and floated the status bar over the composer (16/10). */}
      <div className="relative z-[1] flex flex-col h-full overflow-hidden">
        <TopBar sessionId={sessionId} connected={connected} onQuit={onQuit} />
        {!connected && (
          <div className="bg-[var(--danger-btn)] text-[var(--danger)] text-xs text-center py-1 px-3 border-b border-[var(--danger-border)]">
            ⚠ No connection to backend — is the server running? Run <code className="font-mono">glyph serve</code> (or reopen the app). Reconnecting…
          </div>
        )}
        <StaleServerNotice connected={connected} />
        {connected && !modelStatusState.ready && (
          <div className="bg-[var(--warning-bg)] text-[var(--warning)] text-xs flex items-center justify-center gap-3 py-1 px-3 border-b border-[var(--warning)]">
            <span>⚠ Model not ready — no model is configured or the endpoint is unreachable.</span>
            <button
              className="underline hover:no-underline text-[var(--warning)] font-medium"
              onClick={() => setView('settings')}
            >
              Open Settings
            </button>
          </div>
        )}
        <div className="md:hidden flex items-center gap-2 px-3 py-2 border-b border-[var(--border)] bg-[var(--sidebar)]">
          <button
            onClick={() => setDrawerOpen(true)}
            aria-label="Menu"
            className="text-[var(--muted)] hover:text-[var(--text)]"
          >
            <Icon name="menu" size={18} />
          </button>
          <span className="text-sm font-medium text-[var(--text)]">Glyph</span>
          {/* The same toggle as the top bar's (which a phone does not show), badge and all. */}
          <RailToggle className="ml-auto" />
        </div>
        {drawerOpen && (
          <div
            className="md:hidden fixed inset-0 z-40 bg-black/40"
            onClick={() => setDrawerOpen(false)}
          />
        )}
        {railOpen && (
          <div
            className="md:hidden fixed inset-0 z-40 bg-black/40"
            onClick={() => setRailOpen(false)}
          />
        )}
        <div className="flex flex-1 min-h-0">
          <ProjectSidebar view={view} onNavigate={setView} onOpenSession={openSessionAndCloseDrawer} mobileOpen={drawerOpen} onClose={() => setDrawerOpen(false)} />
          {/* Not g-boot (redesign A2 cleanup, V2): the sidebar and the top bar animate in, but the
              content itself — what a phone screen shows first, often with no session selected yet —
              must never sit behind a clip-path. Master never hid it either; a screenshot taken in the
              ~660ms the entrance clip held it shut read as a blank page below the mobile top bar. */}
          <div className="flex flex-1 min-h-0 min-w-0">
            {view === 'project' && projects.length === 0 && (
              <main className="flex-1 flex items-center justify-center">
                <EmptyState
                  title="No projects"
                  hint="Create a project in the sidebar to get started."
                />
              </main>
            )}
            {view === 'chat' && connected && !modelStatusState.ready && !sessionId && (
              <main className="flex-1 flex items-center justify-center">
                <div className="w-full max-w-md px-4">
                  <SetupCard
                    onReady={refetchModelStatus}
                    onOpenSettings={() => setView('settings')}
                  />
                </div>
              </main>
            )}
            {view === 'chat' && connected && projects.length === 0 && modelStatusState.ready && (
              <main className="flex-1 flex items-center justify-center">
                <EmptyState
                  title="Welcome to Glyph"
                  hint="Glyph is your local agent — it works on your machine and checks its own work. Create a project to get started, and make sure your model is configured in Settings."
                  action={
                    <div className="flex gap-2">
                      <Button onClick={() => useProjects.getState().create('My project')}>
                        <Icon name="plus" size={13} /> Create project
                      </Button>
                      <Button variant="subtle" onClick={() => setView('settings')}>
                        <Icon name="settings" size={13} /> Settings
                      </Button>
                    </div>
                  }
                />
              </main>
            )}
            {view === 'chat' && (connected ? (projects.length > 0 && (modelStatusState.ready || Boolean(sessionId))) : true) && (
              <div className="flex-1 flex flex-col min-h-0 min-w-0">
                {sessionId && (
                  <SessionTabs
                    active={sessionTab}
                    onSelect={(t) => setSessionTab(t)}
                  />
                )}
                {sessionId && sessionTab === 'plan' ? (
                  <LivingPlanPanel sessionId={sessionId} onSwitchToChat={() => setSessionTab('chat')} />
                ) : sessionId && sessionTab === 'changes' ? (
                  <ChangesPanel projectId={projectId} />
                ) : (
                  <ConversationPane
                    sessionId={sessionId}
                    projectId={projectId}
                    title={currentTitle}
                    disabled={!sessionId}
                    onSend={onSend}
                    onStop={onStop}
                    onExport={exportMarkdown}
                    onEdit={onEdit}
                    onRegenerate={onRegenerate}
                    onBranch={onBranch}
                    category={currentCategory}
                    onSetCategory={onSetCategory}
                  />
                )}
              </div>
            )}
            {view === 'search' && <SearchPanel onOpen={openSession} />}
            {view === 'done' && <DonePanel onOpen={openSession} />}
            {view === 'queue' && <QueuePanel onOpenSession={openSession} />}
            {view === 'activity' && <ActivityPanel sessionId={sessionId} />}
            {view === 'knowledge' && <KnowledgePanel projectId={projectId} />}
            {view === 'cron' && <CronPanel projectId={projectId} />}
            {view === 'vars' && <VariablesPanel projectId={projectId} />}
            {view === 'settings' && <SettingsPanel />}
            {view === 'inbox' && <InboxPanel onOpenSession={openSession} />}
            {view === 'overview' && <OverviewPanel onOpenSession={openSession} onOpenProject={openProject} />}
            {view === 'processes' && <ProcessPanel />}
            {view === 'mcp' && <McpPanel />}
            {view === 'repos' && <ReposPanel onOpenSession={openSession} onOpenProject={openProject} />}
            {view === 'new-project' && (
              <NewProjectFlow sessionId={sessionId} onDone={() => setView('chat')} />
            )}
            {/* Only a project the list knows has a page: the hidden No-project one (selected while its
                chat is on screen) would render as a broken, empty project. */}
            {view === 'project' && projects.length > 0 && (projects.some((p) => p.id === projectId)
              ? <ProjectPanel projectId={projectId} projectName={projects.find((p) => p.id === projectId)?.name ?? ''} onOpenSession={openSession} tab={projectTab} onTabChange={setProjectTab} />
              : (
                <main className="flex-1 flex items-center justify-center">
                  <EmptyState
                    title="No project page"
                    hint="This chat belongs to no project. Pick a project's name in the sidebar or on the Overview to open its page."
                  />
                </main>
              ))}
            <ActivityRail sessionId={sessionId} onOpenSession={openSession} onNavigate={setView} open={railOpen} onClose={closeRailDrawer} />
          </div>
        </div>
        {/* Source control is one item INSIDE the status bar now (`⎇ <branch> · N changed`, its
            popover holding what the strip above it held), and absent whenever the project's
            repositories have nothing waiting. */}
        <StatusBar sessionId={sessionId} projectId={projectId} />
        {/* Additive navigation: ⌘K reaches every destination the sidebar and the tab strips do, and
            neither of them gives anything up for it. The project's name and whether a session is open
            are what section the list — and what decide whether the destinations that need one are
            listed at all. */}
        <CommandPalette
          projectName={projects.find((p) => p.id === projectId)?.name ?? null}
          hasSession={Boolean(sessionId)}
          noProject={projectId === NO_PROJECT_ID}
          actions={paletteActions}
          onRun={goToPlace}
        />
        <Toasts />
        <ConfirmDialog />
        <NewChatDialog onOpenSession={openSessionAndCloseDrawer} onOpenProject={openProject} />
      </div>
    </>
  )
}
