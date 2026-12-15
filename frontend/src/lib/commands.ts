import type { IconName } from '../components/Icon'
import type { View } from '../components/ProjectSidebar'
import type { ProjectTab } from '../components/ProjectPanel'
import type { SessionTab } from '../components/SessionTabs'
import { fuzzyScore } from './fuzzy'

// Where a palette entry lands. `view` is the app's own top-level view; the two optional fields go
// one level deeper, into the tab strips that live inside a view — so "Components" is a destination
// in the palette even though it is a tab inside a panel inside a view.
export type CommandTarget = { view: View; projectTab?: ProjectTab; sessionTab?: SessionTab }

/** The palette's groups, in the order they are listed (see `commandSections`). */
export type PaletteGroup = 'Session' | 'Project' | 'Go to' | 'Toggles' | 'Settings'
export const PALETTE_GROUPS: readonly PaletteGroup[] = ['Session', 'Project', 'Go to', 'Toggles', 'Settings']

export type Command = {
  id: string
  label: string
  // WHERE it is listed, and searchable. The palette is grouped (redesign A2 Task 4) Session, Project,
  // Go to, Toggles, Settings: what the session on screen owns, what the open project owns (headed by
  // the project's own NAME, which is what keeps the project's "Overview" apart from Glyph's), every
  // other place, then the switches and the settings pages. A place is never a toggle.
  group: Exclude<PaletteGroup, 'Toggles'>
  icon: IconName
  // What a person might type instead of the label. Nothing here is decoration: every word is one
  // someone has actually called the thing.
  keywords: string[]
  target: CommandTarget
}

export const COMMANDS: Command[] = [
  { id: 'chat', label: 'Chat', group: 'Session', icon: 'session',
    keywords: ['conversation', 'talk', 'message', 'agent', 'session'],
    target: { view: 'chat', sessionTab: 'chat' } },
  { id: 'plan', label: 'Plan', group: 'Session', icon: 'list',
    keywords: ['blueprint', 'tasks', 'steps', 'tree', 'progress'],
    target: { view: 'chat', sessionTab: 'plan' } },
  { id: 'changes', label: 'Changes', group: 'Session', icon: 'branch',
    keywords: ['git', 'source control', 'diff', 'commit', 'uncommitted', 'review'],
    target: { view: 'chat', sessionTab: 'changes' } },

  { id: 'project-parts', label: 'Parts', group: 'Project', icon: 'project',
    keywords: ['repositories', 'sub-projects', 'modules', 'multi repo'],
    target: { view: 'project', projectTab: 'parts' } },
  { id: 'project-desk', label: 'Issue desk', group: 'Project', icon: 'list',
    keywords: ['issues', 'github', 'autopilot', 'fix on beta', 'investigate', 'beta', 'deploy'],
    target: { view: 'project', projectTab: 'desk' } },
  { id: 'project-devenv', label: 'Dev env', group: 'Project', icon: 'terminal',
    keywords: ['dev server', 'environment', 'run', 'start', 'preview', 'build'],
    target: { view: 'project', projectTab: 'devenv' } },
  { id: 'project-settings', label: 'Project settings', group: 'Project', icon: 'settings',
    keywords: ['folder', 'root', 'directory', 'memory', 'thinking depth', 'reset', 'start over'],
    target: { view: 'project', projectTab: 'settings' } },

  { id: 'overview', label: 'Overview', group: 'Go to', icon: 'project',
    keywords: ['dashboard', 'home', 'status', 'everything'],
    target: { view: 'overview' } },
  // The way IN. Every other `view: 'project'` entry carries a tab and is therefore hidden while no
  // project is selected — which is exactly when a person needs to get to the project panel. This
  // one is system-owned, always listed, and lands on whatever tab the panel was last on.
  { id: 'project', label: 'Project', group: 'Go to', icon: 'project',
    keywords: ['open project', 'project panel', 'switch project', 'current project'],
    target: { view: 'project' } },
  // The same way IN, one flag over. `chat` and `plan` both carry a sessionTab and are hidden while
  // no session is open — which is exactly when a person needs the chat view, because that is where
  // a session is started from. The view has designed empty states (App.tsx:488-505), so this lands
  // somewhere real rather than on a blank screen.
  // NOT labelled "Chat": that is the Session tab's name, and two rows reading the same word in one
  // list is the exact duplication this sectioning exists to remove ("Overview" and "Integrations"
  // were the two that prompted it). This one is the place you land to pick or start a session.
  // Label and keywords are chosen so the SUBSEQUENCE filter does not make this a noisy neighbour:
  // "Conversations" was the first try and it is a subsequence of "cron" (C-o-n-versati-o-n-s), so
  // typing the one surfaced the other. Same reason 'conversation' is not a keyword here.
  { id: 'chat-view', label: 'Sessions', group: 'Go to', icon: 'session',
    keywords: ['chat', 'talk', 'start'],
    target: { view: 'chat' } },
  { id: 'inbox', label: 'Inbox', group: 'Go to', icon: 'session',
    keywords: ['unread', 'notifications', 'attention'],
    target: { view: 'inbox' } },
  // The chats marked done: read them, or reopen one (they leave the sidebar's list).
  { id: 'done', label: 'Done', group: 'Go to', icon: 'archive',
    keywords: ['finished', 'closed', 'reopen', 'archive'],
    target: { view: 'done' } },
  { id: 'search', label: 'Search', group: 'Go to', icon: 'search',
    keywords: ['find', 'lookup', 'sessions', 'history'],
    target: { view: 'search' } },
  { id: 'knowledge', label: 'Skills & memory', group: 'Go to', icon: 'skills',
    keywords: ['knowledge', 'learned', 'remember', 'playbooks'],
    target: { view: 'knowledge' } },
  { id: 'vars', label: 'Variables', group: 'Go to', icon: 'variables',
    keywords: ['env', 'secrets', 'keys', 'tokens'],
    target: { view: 'vars' } },
  { id: 'cron', label: 'Cron jobs', group: 'Go to', icon: 'cron',
    keywords: ['schedule', 'recurring', 'timer', 'shift'],
    target: { view: 'cron' } },
  { id: 'processes', label: 'Processes', group: 'Go to', icon: 'play',
    keywords: ['running', 'servers', 'ports', 'terminal'],
    target: { view: 'processes' } },
  { id: 'mcp', label: 'Integrations', group: 'Go to', icon: 'globe',
    keywords: ['mcp', 'servers', 'tools', 'connectors', 'external'],
    target: { view: 'mcp' } },
  { id: 'repos', label: 'Repos', group: 'Go to', icon: 'branch',
    keywords: ['git', 'github', 'repositories', 'pull requests', 'branches'],
    target: { view: 'repos' } },
  { id: 'queue', label: 'Queue', group: 'Go to', icon: 'hourglass',
    keywords: ['tasks', 'waiting', 'pending', 'paused'],
    target: { view: 'queue' } },
  { id: 'activity', label: 'Activity', group: 'Go to', icon: 'activity',
    keywords: ['log', 'events', 'timeline', 'what happened'],
    target: { view: 'activity' } },
  { id: 'settings', label: 'Settings', group: 'Settings', icon: 'settings',
    keywords: ['preferences', 'model', 'llm', 'config', 'roles', 'sampling'],
    target: { view: 'settings' } },
  { id: 'new-project', label: 'New project', group: 'Go to', icon: 'plus',
    keywords: ['create', 'start', 'add project', 'blueprint'],
    target: { view: 'new-project' } },
]

// Something the palette DOES rather than somewhere it goes: pinning the session on screen, opening
// the source-control popover, a composer switch. Built by the app from its live state (a set-aside
// entry is only listed while it exists) and listed in the group it belongs to, beside the places
// there, with its keyboard shortcut when it has one. Kept apart from `Command` so every destination
// keeps a `target` the type system can check. A toggle's "shortcut" is the `/` command that does the
// same thing. The id is stable across label changes ("Verify: turn on" / "turn off" is one id), which
// is what lets "the last used first" find it again.
export type PaletteAction = {
  id: string
  label: string
  group: PaletteGroup
  icon: IconName
  keywords: string[]
  /** The chord — or the `/` command — that does the same thing, as a label (lib/platform.ts). */
  shortcut?: string
  run: () => void
}

export type PaletteEntry = Command | PaletteAction

// A term that is only in the keywords, the group or the heading: it matched, but on a word the
// person did not see in the row, so it ranks with a scattered label match rather than a strong one.
const KEYWORD_HIT = 3

// How well one typed word holds against an entry: fuzzily against the LABEL (lib/fuzzy.ts — letters
// in order, word starts and runs scored), or as a plain substring of the label, group, heading or
// keywords. Deliberately fuzzy on the label only — run over the keywords too it would match nearly
// everything and the filter would stop meaning anything ("dvnv" → "Dev env" is the label).
function termScore(term: string, label: string, hay: string): number | null {
  const onLabel = fuzzyScore(term, label)
  const inHay = hay.includes(term) ? KEYWORD_HIT : null
  if (onLabel === null) return inHay
  return inHay === null ? onLabel : Math.max(onLabel, inHay)
}

/** The entry's score for a query, or null when a word does not hold. Every word typed has to hold
 *  (AND, because narrowing is the only reason to type a second one); the scores add up. `extra` is
 *  the heading the entry is listed under — the project's NAME, once it has one — so the word a person
 *  can see above the row is a word they can type. */
export function scoreEntry(
  c: Pick<Command, 'label' | 'keywords'> & { group: string }, query: string, extra = '',
): number | null {
  const q = query.trim().toLowerCase()
  if (!q) return 0
  const hay = `${c.label} ${c.group} ${extra} ${c.keywords.join(' ')}`.toLowerCase()
  let total = 0
  for (const t of q.split(/\s+/)) {
    const s = termScore(t, c.label, hay)
    if (s === null) return null
    total += s
  }
  return total
}

type Ranked<T> = { c: T; score: number; recent: number; at: number }
const NOT_RECENT = Number.MAX_SAFE_INTEGER
// Best score first; between equal scores, the more recently used. (Callers then fall back to the
// usual order: an entry's place in its section, or a section's place in the list.)
const byMatch = <T,>(a: Ranked<T>, b: Ranked<T>) => b.score - a.score || a.recent - b.recent

function rank<T extends Pick<Command, 'label' | 'keywords'> & { group: string; id?: string }>(
  commands: T[], query: string, extra: string, recent: readonly string[],
): Ranked<T>[] {
  const out: Ranked<T>[] = []
  commands.forEach((c, at) => {
    const score = scoreEntry(c, query, extra)
    if (score === null) return
    const r = c.id === undefined ? -1 : recent.indexOf(c.id)
    out.push({ c, score, recent: r < 0 ? NOT_RECENT : r, at })
  })
  return out.sort((a, b) => byMatch(a, b) || a.at - b.at)
}

/** The entries every typed word holds for, best match first (the usual order between equals). */
export function filterCommands<T extends Pick<Command, 'label' | 'keywords'> & { group: string }>(
  commands: T[], query: string, extra = '',
): T[] {
  if (!query.trim()) return commands
  return rank(commands, query, extra, []).map((r) => r.c)
}

// A heading and the entries it holds. `Recent` is only ever the first one (see `filterSections`).
export type CommandSection<T = PaletteEntry> = { id: PaletteGroup | 'Recent'; title: string; commands: T[] }

// What the palette needs to know about the app to say whose destinations these are.
export type PaletteContext = {
  // The selected project's real name. Null/blank means none is selected — and then the project's
  // destinations and actions are not shown at all, because they point at no project.
  projectName?: string | null
  hasSession?: boolean
  /** The hidden No-project project is selected (a No-project chat is on screen). It has no page,
   *  so no destination into the project panel is listed — not even the always-there `project`. */
  noProject?: boolean
}

// Grouped Session, Project, Go to, Toggles, Settings: what you have open comes before the app around
// it, the switches and the settings pages last. The project's section is headed by the project's
// NAME — "Overview" under `My project` and "Overview" under `Go to` need no further explanation.
// An action sits in its group after that group's places.
//
// A section is absent, not empty and not greyed, when its owner is: rows that act on no session, or
// navigate to a panel with no project behind it, are the error a flat list hides. `project` and
// `chat-view` (the views themselves) are under Go to, so hiding the project's or the session's rows
// never hides the way in.
export function commandSections<A extends PaletteAction = never>(
  commands: Command[], ctx: PaletteContext, actions: A[] = [],
): CommandSection<Command | A>[] {
  const projectName = (ctx.projectName ?? '').trim()
  const titles: Record<PaletteGroup, string | null> = {
    Session: ctx.hasSession ? 'Session' : null,
    Project: projectName || null,
    'Go to': 'Go to',
    Toggles: 'Toggles',
    Settings: 'Settings',
  }
  const sections: CommandSection<Command | A>[] = []
  for (const id of PALETTE_GROUPS) {
    const title = titles[id]
    if (title === null) continue
    const entries: (Command | A)[] = [
      ...commands.filter((c) => c.group === id && !(ctx.noProject && c.target.view === 'project')),
      ...actions.filter((a) => a.group === id),
    ]
    if (entries.length) sections.push({ id, title, commands: entries })
  }
  return sections
}

// Two ways of reading the same sections.
//
// Nothing typed: the list as grouped, led by a `Recent` section holding what this viewer chose last
// (`recent`, newest first; lib/paletteRecent.ts) — each taken OUT of its own group, so no row is
// listed twice and the arrow keys never visit the same thing two times. A remembered id that is not
// on offer now (no session open, a stash since put back) is simply skipped.
//
// A query: every section filtered and ranked (lib/fuzzy.ts), and the sections themselves ordered by
// their best match, so the row Enter takes is the best match wherever it lives. Filtering runs
// across all the sections and never between them — the grouping is a way of reading the list, not a
// way of narrowing it. Between equal scores the more recent entry wins, then the usual order.
// A section that lost every row goes with them — a heading over nothing is worse than no heading.
export function filterSections<T extends PaletteEntry>(
  sections: CommandSection<T>[], query: string, recent: readonly string[] = [],
): CommandSection<T>[] {
  if (!query.trim()) {
    if (!recent.length) return sections
    const byId = new Map(sections.flatMap((s) => s.commands.map((c) => [c.id, c] as const)))
    const lead = recent.map((id) => byId.get(id)).filter((c): c is T => c !== undefined)
    if (!lead.length) return sections
    const taken = new Set(lead.map((c) => c.id))
    const rest = sections
      .map((s) => ({ ...s, commands: s.commands.filter((c) => !taken.has(c.id)) }))
      .filter((s) => s.commands.length > 0)
    return [{ id: 'Recent', title: 'Recent', commands: lead }, ...rest]
  }
  return sections
    .map((s, at) => ({ s, at, ranked: rank(s.commands, query, s.title, recent) }))
    .filter((x) => x.ranked.length > 0)
    .sort((a, b) => byMatch(a.ranked[0], b.ranked[0]) || a.at - b.at)
    .map(({ s, ranked }) => ({ ...s, commands: ranked.map((r) => r.c) }))
}
