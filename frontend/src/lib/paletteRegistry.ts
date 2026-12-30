import type { PaletteAction } from './commands'
import { NO_PROJECT_ID, type SourceControlRepo } from './api'
import { railChord } from './platform'
import { useRail } from '../store/rail'
import { useNewChat } from '../store/newChat'
import { askDeleteSession, togglePinById } from '../store/sessions'
import { askDeleteProject } from '../store/projects'
import { composerToggleActions, type ToggleState } from '../store/composer'
import type { ChatModels } from './api'
import { modelPaletteActions } from './sessionModel'
import { sourceControlActions } from '../components/SourceControlBar'
import { useToasts } from '../store/toasts'

// ⌘K's action registry (redesign A2 Task 4): everything the palette can DO, as opposed to the places
// it goes (COMMANDS). Every control this plan took off a screen is registered here, so it stays
// reachable — with its keyboard shortcut, or its `/` command, shown beside it:
//   Session   pin / unpin, rename, delete — the session on screen (Task 3 moved them into RowMenus)
//   Project   commit / set aside / put back (Task 0's status item), delete the project on screen
//   Toggles   the activity rail (Task 0), the composer's switches (Task 2)
// Decisions (approve, reject, run the plan, stop) are never here: they stay buttons.
//
// Pure over its input, so the app builds it with useMemo on exactly these inputs and the palette
// opens without rebuilding anything. Everything a `run` needs beyond the ids is read from the stores
// at the moment it runs — the confirmation names the session's CURRENT title, not the one it had
// when the list was built.

export type RegistryInput = {
  /** The session on screen; null when none is open. `listed`: it has a row in the sidebar's list
   *  of open chats — a done chat (opened from Search) has none, so its row editor cannot open. */
  session: { id: string; pinned: boolean; listed: boolean } | null
  /** The project on screen; null when none is selected. */
  projectId: string | null
  /** What the status bar's source-control item holds (store/sourceControl). */
  scRepos: SourceControlRepo[]
  /** The session on screen's composer switches, so each label says what choosing it does. */
  toggles: ToggleState
  /** Opens the sidebar row's own inline editor for this session (App: shows the drawer on a phone). */
  onRenameSession: (sessionId: string) => void
  /** The open session's model and the models on offer, for the "Model: …" entries. */
  model?: { current: string; listing: ChatModels | null }
  /** Every project the person can see, each a way to its page (the sidebar reaches a project only
   *  through one of its open chats). */
  projects?: { id: string; name: string }[]
  /** Selects the project and shows its page (App: closes the phone drawer too). */
  onOpenProject?: (projectId: string) => void
}

export function paletteRegistry(input: RegistryInput): PaletteAction[] {
  const { session, projectId } = input
  const out: PaletteAction[] = []

  out.push({ id: 'new-chat', label: 'New chat…', group: 'Session', icon: 'plus',
    keywords: ['start', 'conversation', 'session', 'create', 'project'],
    run: () => useNewChat.getState().open('pick') })

  if (session) {
    const id = session.id
    out.push(
      { id: 'session-pin', label: session.pinned ? 'Unpin session' : 'Pin session', group: 'Session',
        icon: 'pin', keywords: ['pin', 'unpin', 'favourite', 'keep on top'],
        run: () => { void togglePinById(id) } },
      ...(session.listed ? [{ id: 'session-rename', label: 'Rename session…', group: 'Session' as const,
        icon: 'edit' as const, keywords: ['title', 'name'], run: () => input.onRenameSession(id) }] : []),
      { id: 'session-delete', label: 'Delete session…', group: 'Session', icon: 'delete',
        keywords: ['remove', 'discard', 'history'], run: () => { void askDeleteSession(id) } },
      ...modelPaletteActions(id, input.model?.current ?? '', input.model?.listing ?? null),
    )
  }

  if (projectId) {
    out.push(...sourceControlActions(input.scRepos))
    // The hidden No-project project is Glyph's own; it is never the person's to delete.
    if (projectId !== NO_PROJECT_ID) {
      out.push({ id: 'project-delete', label: 'Delete project…', group: 'Project', icon: 'delete',
        keywords: ['remove', 'project'], run: () => { void askDeleteProject(projectId).catch((e) =>
          useToasts.getState().push(e instanceof Error ? e.message : 'Could not delete the project', 'error')) } })
    }
  }

  for (const p of input.projects ?? []) {
    if (p.id === NO_PROJECT_ID) continue
    out.push({ id: `open-project:${p.id}`, label: `Open project: ${p.name}`, group: 'Go to', icon: 'project',
      keywords: ['project', 'switch project', 'parts', 'setup'],
      run: () => input.onOpenProject?.(p.id) })
  }

  out.push({ id: 'toggle-rail', label: 'Toggle activity rail', group: 'Toggles', icon: 'activity',
    keywords: ['sidebar', 'right', 'panel', 'queue', 'approvals', 'show', 'hide'],
    shortcut: railChord(), run: () => useRail.getState().toggle() })
  out.push(...composerToggleActions(session?.id ?? null, input.toggles))
  return out
}
