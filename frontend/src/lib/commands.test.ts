import { describe, it, expect, vi } from 'vitest'
import { COMMANDS, filterCommands, commandSections, filterSections, type PaletteAction } from './commands'
import { NAV, type View } from '../components/ProjectSidebar'
import { PROJECT_TABS } from '../components/ProjectPanel'
vi.mock('./api')

// The palette is only a replacement for the 22 panels if it REACHES all of them. The two lists the
// app navigates by (the sidebar's NAV and the project's tabs) are imported rather
// than retyped, so adding a destination to the app without adding it here fails right here.
// The tests below check that the palette REACHES everything the app navigates by, by reading the
// app's own arrays. That direction is sound, and it is only half the question: driving both sides
// of an assertion from one array means the array can LOSE an entry and every test moves with it.
// Deleting the `capabilities` tab left Capabilities unreachable and the suite stayed green at 98
// files / 710 passed; deleting `repos` from NAV did the same. So the destinations are written out
// here, once, and a vanished one fails right here.
describe('the app has not silently lost a destination', () => {
  // Search left the sidebar for its own field at the top of the list (open-chats sidebar); Done came in.
  it('still has all ten system destinations in the sidebar', () => {
    expect(NAV.map((n) => n.view)).toEqual([
      'overview', 'inbox', 'done', 'knowledge', 'vars', 'cron', 'processes',
      'mcp', 'repos', 'settings',
    ])
  })

  // Three since 2026-11-28: Improve, Components, Integrations and the old Overview went. Four since
  // 30/11: the issue desk left Parts for its own tab.
  it('has the four tabs inside the project panel', () => {
    expect(PROJECT_TABS.map((t) => t.id)).toEqual(['parts', 'desk', 'devenv', 'settings'])
  })

  it('has a project command for each tab and no others', () => {
    const project = COMMANDS.filter((c) => c.group === 'Project').map((c) => c.id)
    expect(project).toEqual(['project-parts', 'project-desk', 'project-devenv', 'project-settings'])
    for (const c of COMMANDS.filter((c) => c.group === 'Project')) {
      expect(PROJECT_TABS.map((t) => t.id)).toContain(c.target.projectTab)
    }
  })
})

// The third list the app navigates by is the `View` union itself, and it is the one no runtime
// assertion can see: a type has no runtime form to iterate, so a 21st view added to it would be
// reachable from nothing and break no test. Written out once here, it is guarded from both sides by
// the BUILD (`npm run build` runs `tsc -b`, and this file is inside `include: ["src"]`) rather than
// by vitest, which strips types away:
//   * `satisfies` rejects a typo or an entry that is not a View;
//   * `_NoViewLeftBehind` collapses to `true` only while every View is listed. Add one to the union
//     without adding it here and it becomes a tuple, so the assignment below stops compiling.
const ALL_VIEWS = [
  'chat', 'knowledge', 'cron', 'settings', 'vars', 'search', 'queue', 'activity',
  'inbox', 'overview', 'processes', 'project', 'mcp', 'repos', 'new-project', 'done',
] as const satisfies readonly View[]

type _Unlisted = Exclude<View, (typeof ALL_VIEWS)[number]>
type _NoViewLeftBehind = [_Unlisted] extends [never] ? true
  : ['this View is reachable from nothing and checked by nothing', _Unlisted]
const _everyViewIsListed: _NoViewLeftBehind = true

describe('the palette covers the navigation surface', () => {
  const views = COMMANDS.map((c) => c.target.view)

  it('reaches every system destination in the sidebar', () => {
    for (const n of NAV) expect(views).toContain(n.view)
  })

  // Reached from the Activity rail's "View all" links and the blueprint's start button — not from
  // the sidebar at all, which is exactly why they are easy to forget.
  it('reaches the destinations that have no sidebar entry', () => {
    for (const v of ['chat', 'queue', 'activity', 'new-project', 'project', 'search']) expect(views).toContain(v)
  })

  it('reaches every tab inside the project panel', () => {
    const tabs = COMMANDS.filter((c) => c.target.projectTab).map((c) => c.target.projectTab)
    for (const t of PROJECT_TABS) expect(tabs).toContain(t.id)
  })

  // The union itself, not just the two arrays the sidebar is built from. `ALL_VIEWS` is pinned
  // against the union at compile time (see below the previous describe), so this cannot drift into
  // checking a list that has quietly lost an entry.
  it('reaches every view the app can be in', () => {
    for (const v of ALL_VIEWS) expect(views).toContain(v)
  })

  it('reaches both session tabs', () => {
    const tabs = COMMANDS.filter((c) => c.target.sessionTab).map((c) => c.target.sessionTab)
    expect(tabs).toEqual(expect.arrayContaining(['chat', 'plan']))
  })

  // Every other `view: 'project'` entry carries a projectTab, and those are hidden when no project
  // is selected (see commandSections). This one is the way IN and must survive that.
  it('reaches the project view without going through a project tab', () => {
    expect(COMMANDS.some((c) => c.target.view === 'project' && !c.target.projectTab)).toBe(true)
  })

  // The same hole, one flag over. `chat` and `plan` both carry a sessionTab, so both vanish with
  // `hasSession: false` — and then the chat view, which is where a person starts, is reachable from
  // nothing. Closed for projects and left open for sessions is the shape a reviewer caught here.
  it('reaches the chat view without going through a session tab', () => {
    expect(COMMANDS.some((c) => c.target.view === 'chat' && !c.target.sessionTab)).toBe(true)
  })

  it('gives every entry a distinct id, so the selected row is never ambiguous', () => {
    expect(new Set(COMMANDS.map((c) => c.id)).size).toBe(COMMANDS.length)
  })
})

describe('filterCommands', () => {
  const labels = (q: string) => filterCommands(COMMANDS, q).map((c) => c.label)

  it('returns everything for an empty query', () => {
    expect(filterCommands(COMMANDS, '   ')).toHaveLength(COMMANDS.length)
  })

  // The whole point of keywords: a person hunting a destination types what they call it, not what we
  // called it. A label-only filter answers "folder" with nothing.
  it('finds a destination by a word that is not in its label', () => {
    expect(labels('folder')).toContain('Project settings')
    expect(labels('modules')).toContain('Parts')
    expect(labels('github')).toContain('Repos')
  })

  it('matches on the group, so "project parts" narrows instead of finding nothing', () => {
    expect(labels('project parts')).toEqual(['Parts'])
  })

  // Every term has to hold. An OR would answer this with most of the list.
  it('requires all the words typed, not any of them', () => {
    const r = labels('mcp servers')
    expect(r).toContain('Integrations')
    expect(r).not.toContain('Processes')
  })

  it('matches a label typed without its vowels', () => {
    expect(labels('dvnv')).toContain('Dev env')
  })

  it('answers a query nothing matches with nothing', () => {
    expect(filterCommands(COMMANDS, 'zzzqqq')).toEqual([])
  })

  it('ignores case and surrounding space', () => {
    expect(labels('  PARTS ')).toContain('Parts')
  })
})

// One flat list of 28 destinations was one namespace holding two address spaces. "Overview" is both
// a system view and a project tab; "Integrations" is both the MCP panel and the code-integration
// map. A group word printed beside each row does not stop those reading as siblings — so the
// ownership moves up into a section header, and the project's section is headed by the PROJECT'S
// OWN NAME. That is what makes the two Overviews obviously different.
describe('commandSections', () => {
  const open = { projectName: 'Acme', hasSession: true }
  const titles = (ctx: Parameters<typeof commandSections>[1]) =>
    commandSections(COMMANDS, ctx).map((s) => s.title)
  const flat = (ctx: Parameters<typeof commandSections>[1]) =>
    commandSections(COMMANDS, ctx).flatMap((s) => s.commands.map((c) => c.id))

  // The whole point. A header reading "Project" would leave the two Overviews indistinguishable,
  // which is the complaint this exists to answer.
  it('heads the project section with the project’s real name, not the word "Project"', () => {
    expect(commandSections(COMMANDS, open).find((s) => s.id === 'Project')!.title).toBe('Acme')
    expect(titles(open)).not.toContain('Project')
  })

  // Redesign A2 Task 4: the palette is grouped Session, Project, Go to, Toggles, Settings. Glyph's
  // own places are where you GO; the settings page is its own group.
  it('heads the rest of the places "Go to", and the settings pages "Settings"', () => {
    expect(titles(open)).toEqual(['Session', 'Acme', 'Go to', 'Settings'])
    expect(titles(open)).not.toContain('Glyph')
    expect(titles(open)).not.toContain('System')
  })

  // Written out rather than derived from COMMANDS: driving both sides of the assertion from the
  // same array means a destination can vanish from the app and every test moves with it. This is
  // the same reason the coverage lists above are literal.
  it('puts every project-owned destination under the project’s name, in order', () => {
    const project = commandSections(COMMANDS, open).find((s) => s.id === 'Project')!
    expect(project.commands.map((c) => c.id)).toEqual([
      'project-parts', 'project-desk', 'project-devenv', 'project-settings',
    ])
  })

  it('puts every other place under Go to, in order', () => {
    const goTo = commandSections(COMMANDS, open).find((s) => s.title === 'Go to')!
    expect(goTo.commands.map((c) => c.id)).toEqual([
      'overview', 'project', 'chat-view', 'inbox', 'done', 'search', 'knowledge', 'vars', 'cron',
      'processes', 'mcp', 'repos', 'queue', 'activity', 'new-project',
    ])
  })

  it('puts the session destinations under Session, and the settings page under Settings', () => {
    const s = commandSections(COMMANDS, open)
    expect(s.find((x) => x.title === 'Session')!.commands.map((c) => c.id)).toEqual(['chat', 'plan', 'changes'])
    expect(s.find((x) => x.title === 'Settings')!.commands.map((c) => c.id)).toEqual(['settings'])
  })

  // Not "shown greyed out" and not "shown empty": absent. Eight rows that navigate to a panel with
  // no project behind it are the error the flat namespace was hiding.
  it('leaves the project section out entirely when no project is selected', () => {
    expect(titles({ projectName: null, hasSession: true })).toEqual(['Session', 'Go to', 'Settings'])
    expect(flat({ projectName: null, hasSession: true })).not.toContain('project-parts')
  })

  it('treats a blank name as no project rather than heading a section with nothing', () => {
    expect(titles({ projectName: '   ', hasSession: false })).toEqual(['Go to', 'Settings'])
  })

  // App knows this: `sessionId` is `useSessions((s) => s.selectedId)`, null until one is opened.
  it('leaves the session section out when no session is open', () => {
    expect(titles({ projectName: 'Acme', hasSession: false }))
      .toEqual(['Acme', 'Go to', 'Settings'])
    expect(flat({ projectName: 'Acme', hasSession: false })).not.toContain('chat')
  })

  // Hiding the project's TABS must not hide the way IN. `project` is a system view — it opens the
  // panel, and without it a person with no project selected cannot reach a project at all from here.
  it('still reaches the project view itself when nothing is selected', () => {
    const bare = commandSections(COMMANDS, { projectName: null, hasSession: false })
    const way = bare.flatMap((s) => s.commands).find((c) => c.id === 'project')
    expect(way?.target).toEqual({ view: 'project' })
    expect(bare.find((s) => s.title === 'Go to')!.commands).toContain(way)
  })

  // The twin of the test above, for the flag a reviewer found still open. With no session, `chat`
  // and `plan` both vanish — and the chat view is where a session is STARTED from, so hiding it
  // makes the palette a dead end at exactly the moment a person needs it most.
  it('still reaches the chat view itself when no session is open', () => {
    const bare = commandSections(COMMANDS, { projectName: null, hasSession: false })
    const way = bare.flatMap((s) => s.commands).find((c) => c.id === 'chat-view')
    expect(way?.target).toEqual({ view: 'chat' })
    expect(bare.find((s) => s.title === 'Go to')!.commands).toContain(way)
  })

  // What is open comes first: the session on screen, then its project, then the rest of Glyph.
  // COMMANDS lists Settings among the system places, so preserving the source order fails here.
  it('orders the groups Session, Project, Go to, Settings', () => {
    expect(flat(open)[0]).toBe('chat')
    expect(flat(open).indexOf('plan')).toBeLessThan(flat(open).indexOf('project-parts'))
    expect(flat(open).indexOf('project-settings')).toBeLessThan(flat(open).indexOf('overview'))
    expect(flat(open).indexOf('new-project')).toBeLessThan(flat(open).indexOf('settings'))
  })

  it('reaches every destination in COMMANDS when a project and a session are both open', () => {
    expect(flat(open).sort()).toEqual(COMMANDS.map((c) => c.id).sort())
  })
})

// The trap: grouping must not become a filter. Typing "parts" has to find Parts wherever it lives.
describe('filterSections', () => {
  const open = { projectName: 'Acme', hasSession: true }
  const sections = () => commandSections(COMMANDS, open)
  const shown = (q: string) =>
    filterSections(sections(), q).map((s) => [s.title, s.commands.map((c) => c.label)] as const)

  it('reaches a destination in the project section', () => {
    expect(shown('parts')).toEqual([['Acme', ['Parts']]])
  })

  it('reaches a destination in the Go to section, past the sections above it', () => {
    expect(shown('cron')).toEqual([['Go to', ['Cron jobs']]])
  })

  it('reaches a destination in the Session section', () => {
    // Two matches, and both belong: the Session tab named Chat, and the system view you land on to
    // pick or start one. Narrowing this to the first would be hiding the filter's reach to keep an
    // old expectation — the same reasoning as the 'blueprint' case below.
    expect(shown('talk')).toEqual([['Session', ['Chat']], ['Go to', ['Sessions']]])
  })

  // "blueprint" is a word for two different things in two different sections. Both come back, each
  // under its own owner — which is the grouping doing its job instead of the filter's.
  it('answers one word with every section that holds a match for it', () => {
    expect(shown('blueprint')).toEqual([['Session', ['Plan']], ['Go to', ['New project']]])
  })

  it('reaches a destination in the Settings section', () => {
    expect(shown('sampling')).toEqual([['Settings', ['Settings']]])
  })

  // Filtering across sections is only useful if the sections that lost everything go away — an
  // empty header is a heading over nothing.
  it('drops a section once nothing in it matches', () => {
    expect(shown('zzzqqq')).toEqual([])
  })

  it('keeps every section when nothing is typed', () => {
    expect(filterSections(sections(), '').map((s) => s.title))
      .toEqual(['Session', 'Acme', 'Go to', 'Settings'])
  })

  // The header is now the only place the ownership is written, so it has to be typeable. Someone
  // who thinks "the Acme stuff" should get the Acme stuff.
  it('matches on the section’s own name, so the project’s name narrows to its destinations', () => {
    const r = filterSections(sections(), 'acme')
    expect(r.map((s) => s.title)).toEqual(['Acme'])
    expect(r[0].commands).toHaveLength(4)
  })

  it('combines the section’s name with a word, the same way the other terms combine', () => {
    expect(shown('acme folder')).toEqual([['Acme', ['Project settings']]])
  })
})

// Redesign A2 Task 4: ⌘K is the home of every action that is not a decision. Actions join the
// places in one list, under the group they belong to, and go with their owner.
describe('actions in the sections', () => {
  const act = (id: string, group: PaletteAction['group'], label = id): PaletteAction =>
    ({ id, label, group, icon: 'list', keywords: [], run: () => {} })
  const actions = [
    act('session-pin', 'Session', 'Pin session'), act('delete-project', 'Project', 'Delete project'),
    act('toggle-verify', 'Toggles', 'Verify: turn on'), act('toggle-rail', 'Toggles', 'Toggle activity rail'),
  ]
  const ids = (ctx: Parameters<typeof commandSections>[1]) =>
    commandSections(COMMANDS, ctx, actions).map((s) => [s.title, s.commands.map((c) => c.id)] as const)

  it('lists each one under its group, after that group’s places, with Toggles before Settings', () => {
    const r = ids({ projectName: 'Acme', hasSession: true })
    expect(r.map(([t]) => t)).toEqual(['Session', 'Acme', 'Go to', 'Toggles', 'Settings'])
    expect(r[0][1]).toEqual(['chat', 'plan', 'changes', 'session-pin'])
    expect(r[1][1].at(-1)).toBe('delete-project')
    expect(r[3][1]).toEqual(['toggle-verify', 'toggle-rail'])
  })

  it('drops the session’s actions with the session, and the project’s with the project', () => {
    const r = ids({ projectName: null, hasSession: false })
    expect(r.map(([t]) => t)).toEqual(['Go to', 'Toggles', 'Settings'])
    expect(r.flatMap(([, c]) => c)).not.toContain('session-pin')
    expect(r.flatMap(([, c]) => c)).not.toContain('delete-project')
  })
})

// Fuzzy matching ranks; it does not only filter. The best match is the one Enter takes.
describe('filterSections ranking', () => {
  const act = (id: string, group: PaletteAction['group'], label: string, keywords: string[] = []): PaletteAction =>
    ({ id, label, group, icon: 'list', keywords, run: () => {} })

  it('puts the best match of a section at its top', () => {
    const sections = commandSections(COMMANDS, { hasSession: true }, [
      act('toggle-a', 'Toggles', 'Approve all: turn on'),
      act('toggle-b', 'Toggles', 'Plan mode: turn on'),
    ])
    const r = filterSections(sections, 'pm')
    expect(r.find((s) => s.id === 'Toggles')!.commands.map((c) => c.id)[0]).toBe('toggle-b')
  })

  it('moves the section holding the best match to the top, whatever its usual place', () => {
    const sections = commandSections(COMMANDS, { hasSession: false }, [
      act('toggle-secrets', 'Toggles', 'Secrets: turn on'),
    ])
    // Variables has "secrets" as a keyword (Go to, above Toggles); the toggle STARTS with it.
    const r = filterSections(sections, 'secrets')
    expect(r.map((s) => s.title)).toEqual(['Toggles', 'Go to'])
  })

  // "repositories" is a keyword of both Parts (the project's) and Repos (Go to): equal scores, so
  // the project's section keeps its usual place above Go to.
  it('keeps the usual order between matches that score the same', () => {
    const r = filterSections(commandSections(COMMANDS, { projectName: 'V', hasSession: true }), 'repositories')
    expect(r.map((s) => [s.title, s.commands.map((c) => c.id)])).toEqual([
      ['V', ['project-parts']], ['Go to', ['repos']],
    ])
  })
})

// "The last used first": with nothing typed, what was chosen last leads the list under "Recent".
describe('recent entries', () => {
  const open = { projectName: 'Acme', hasSession: true }

  it('leads with a Recent section, newest first, taking each entry out of its own group', () => {
    const r = filterSections(commandSections(COMMANDS, open), '', ['settings', 'plan'])
    expect(r[0]).toMatchObject({ id: 'Recent', title: 'Recent' })
    expect(r[0].commands.map((c) => c.id)).toEqual(['settings', 'plan'])
    const rest = r.slice(1).flatMap((s) => s.commands.map((c) => c.id))
    expect(rest).not.toContain('settings')
    expect(rest).not.toContain('plan')
    expect(r.flatMap((s) => s.commands)).toHaveLength(COMMANDS.length)
  })

  it('skips a remembered id that is not on offer now (no session, a vanished stash)', () => {
    const r = filterSections(commandSections(COMMANDS, { hasSession: false }), '', ['plan', 'gone', 'cron'])
    expect(r[0].commands.map((c) => c.id)).toEqual(['cron'])
  })

  it('falls back to the default order with nothing remembered', () => {
    expect(filterSections(commandSections(COMMANDS, open), '', []).map((s) => s.title))
      .toEqual(['Session', 'Acme', 'Go to', 'Settings'])
  })

  it('drops a section that Recent emptied', () => {
    const r = filterSections(commandSections(COMMANDS, open), '', ['settings'])
    expect(r.map((s) => s.title)).toEqual(['Recent', 'Session', 'Acme', 'Go to'])
  })

  // With a query, the score decides; between equal scores, the recent one goes first.
  it('breaks a tie in a query in favour of the recent entry, with no Recent heading', () => {
    const r = filterSections(commandSections(COMMANDS, { hasSession: true }), 'talk', ['chat-view'])
    expect(r.map((s) => s.title)).toEqual(['Go to', 'Session'])
  })
})


// The person's "done" is not the run's ✓ (spec anti-goal): the Done view never wears the check.
describe('the Done destination', () => {
  it('is not drawn with the run-status check', () => {
    expect(COMMANDS.find((c) => c.id === 'done')?.icon).not.toBe('check')
  })
})

// The hidden No-project project has no page, so with its chat on screen there is no Project to go to.
describe('the Project destination with a No-project chat on screen', () => {
  it('is listed normally, and absent with noProject', () => {
    const ids = (ctx: Parameters<typeof commandSections>[1]) =>
      commandSections(COMMANDS, ctx).flatMap((sec) => sec.commands.map((c) => c.id))
    expect(ids({ projectName: 'Glyph' })).toContain('project')
    expect(ids({ projectName: null })).toContain('project')
    expect(ids({ projectName: null, noProject: true })).not.toContain('project')
    expect(ids({ projectName: null, noProject: true })).toContain('overview')
  })
})
