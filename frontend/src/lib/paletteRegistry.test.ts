import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act } from '@testing-library/react'
import { paletteRegistry, type RegistryInput } from './paletteRegistry'
import { COMMANDS, type PaletteAction } from './commands'
import { useSessions } from '../store/sessions'
import { useProjects } from '../store/projects'
import { useConfirm } from '../store/confirm'
import { useRail } from '../store/rail'
import { api, type SourceControlRepo } from './api'
vi.mock('./api')

const repo = (over: Partial<SourceControlRepo> = {}): SourceControlRepo => ({
  part: '', root: '/r', branch: 'master', detached: false, upstream: 'origin/master',
  ahead: 0, remote: 'origin', unpublished: 0, commits: [],
  files: [{ code: 'M', path: 'a.ts' }], message: '',
  set_aside: [{ token: 't1', ref: 'stash@{0}', message: 'x' }], ...over,
})

function input(over: Partial<RegistryInput> = {}): RegistryInput {
  return {
    session: { id: 's1', pinned: false, listed: true },
    projectId: 'p1',
    scRepos: [repo()],
    toggles: { effort: '', verify: false, deepResearch: false, depth: 'grundig', autoApprove: false, planMode: false },
    onRenameSession: vi.fn(),
    ...over,
  }
}

// Every control this plan (redesign A2) took OFF a screen, by the task that moved it and the id it
// is registered under in ⌘K. Written out, not derived: a control that silently drops out of the
// registry must fail here, not move the expectation with it.
const MOVED: { task: string; control: string; id: string; group: PaletteAction['group'] }[] = [
  // Task 0 — the git strip became a status item; the rail hides until asked for
  { task: 'T0', control: 'Commit to <branch> (strip)', id: 'sc-commit:/r', group: 'Project' },
  { task: 'T0', control: 'Set aside (strip)', id: 'sc-set-aside:/r', group: 'Project' },
  { task: 'T0', control: 'Put back <stash> (strip)', id: 'sc-put-back:/r:t1', group: 'Project' },
  { task: 'T0', control: 'Activity rail (always-on column)', id: 'toggle-rail', group: 'Toggles' },
  // Task 2 — the composer's chips
  { task: 'T2', control: 'think / effort pill: inherit', id: 'toggle-think-inherit', group: 'Toggles' },
  { task: 'T2', control: 'think / effort pill: off', id: 'toggle-think-off', group: 'Toggles' },
  { task: 'T2', control: 'think / effort pill: low', id: 'toggle-think-low', group: 'Toggles' },
  { task: 'T2', control: 'think / effort pill: medium', id: 'toggle-think-medium', group: 'Toggles' },
  { task: 'T2', control: 'think / effort pill: high', id: 'toggle-think-high', group: 'Toggles' },
  { task: 'T2', control: 'approve all chip', id: 'toggle-approve-all', group: 'Toggles' },
  { task: 'T2', control: 'plan mode chip', id: 'toggle-plan-mode', group: 'Toggles' },
  { task: 'T2', control: 'verify chip', id: 'toggle-verify', group: 'Toggles' },
  { task: 'T2', control: 'deep research chip', id: 'toggle-deep-research', group: 'Toggles' },
  // Task 3 — the sidebar's hover buttons became RowMenus (keys pin, rename, delete, delete-project);
  // ⌘K acts on the session / project on screen
  { task: 'T3', control: 'session RowMenu `pin`', id: 'session-pin', group: 'Session' },
  { task: 'T3', control: 'session RowMenu `rename`', id: 'session-rename', group: 'Session' },
  { task: 'T3', control: 'session RowMenu `delete`', id: 'session-delete', group: 'Session' },
  { task: 'T3', control: 'project RowMenu `delete-project`', id: 'project-delete', group: 'Project' },
]

describe('the ⌘K registry', () => {
  it('lists every control this plan moved off a screen, in its group', () => {
    const byId = new Map(paletteRegistry(input()).map((a) => [a.id, a]))
    for (const m of MOVED) {
      const a = byId.get(m.id)
      expect(a, `${m.task} ${m.control} → ${m.id} is not in ⌘K`).toBeDefined()
      expect(a!.group, `${m.id}'s group`).toBe(m.group)
    }
  })

  it('gives every entry a distinct id, none shared with a destination', () => {
    const ids = paletteRegistry(input()).map((a) => a.id)
    expect(new Set(ids).size).toBe(ids.length)
    const places = new Set(COMMANDS.map((c) => c.id))
    expect(ids.filter((id) => places.has(id))).toEqual([])
  })

  it('shows a keyboard shortcut, or the / command, wherever one exists', () => {
    const byId = new Map(paletteRegistry(input()).map((a) => [a.id, a]))
    expect(byId.get('toggle-rail')!.shortcut).toMatch(/^(⌘\.|Ctrl \.)$/)
    expect(byId.get('toggle-verify')!.shortcut).toBe('/verify')
    expect(byId.get('toggle-think-high')!.shortcut).toBe('/think high')
  })

  it('offers the session’s actions only with a session on screen, the project’s only with a project', () => {
    const ids = paletteRegistry(input({ session: null, projectId: null, scRepos: [] })).map((a) => a.id)
    expect(ids).toEqual(['new-chat', 'toggle-rail'])
  })

  it('says Pin or Unpin by what the session on screen is', () => {
    const label = (pinned: boolean) =>
      paletteRegistry(input({ session: { id: 's1', pinned, listed: true } })).find((a) => a.id === 'session-pin')!.label
    expect(label(false)).toBe('Pin session')
    expect(label(true)).toBe('Unpin session')
  })

  // The switcher is gone and the badge on a chat row is one way to a project page; a project with
  // no open chat has no row, so ⌘K lists every project the person can see.
  it('offers "Open project: <name>" for every visible project, and none for No project', () => {
    const onOpenProject = vi.fn()
    const actions = paletteRegistry(input({
      projects: [{ id: 'p1', name: 'Alpha' }, { id: 'p2', name: 'Beta' }, { id: 'no-project', name: 'No project' }],
      onOpenProject,
    }))
    const open = actions.filter((a) => a.id.startsWith('open-project:'))
    expect(open.map((a) => [a.id, a.label, a.group])).toEqual([
      ['open-project:p1', 'Open project: Alpha', 'Go to'],
      ['open-project:p2', 'Open project: Beta', 'Go to'],
    ])
    open[1].run()
    expect(onOpenProject).toHaveBeenCalledWith('p2')
  })

  // A done chat (opened from Search) has no row in the sidebar, so the row's editor cannot open.
  it('offers no Rename session… for a chat that is not in the sidebar’s list', () => {
    const ids = paletteRegistry(input({ session: { id: 's1', pinned: false, listed: false } })).map((a) => a.id)
    expect(ids).not.toContain('session-rename')
    expect(ids).toContain('session-pin')
    expect(ids).toContain('session-delete')
  })

  it('offers no Delete project… for the hidden No-project project', () => {
    const ids = paletteRegistry(input({ projectId: 'no-project' })).map((a) => a.id)
    expect(ids).not.toContain('project-delete')
  })
})

describe('what the registry’s own entries do', () => {
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
  const run = (id: string, over: Partial<RegistryInput> = {}) =>
    act(() => { paletteRegistry(input(over)).find((a) => a.id === id)!.run() })

  beforeEach(() => {
    vi.resetAllMocks()
    useConfirm.setState({ open: false, opts: null, resolve: null, checked: false })
    useSessions.setState({
      sessions: [
        { id: 's1', project_id: 'p1', title: 'First', status: 'idle', pinned: 0 },
        { id: 's2', project_id: 'p1', title: 'Second', status: 'idle', pinned: 0 },
      ],
      selectedId: 's1',
    })
    useProjects.setState({ projects: [{ id: 'p1', name: 'Proj', role: '' }], selectedId: 'p1' })
    vi.mocked(api.deleteProject).mockResolvedValue({ ok: true } as never)
  })

  it('pins the session on screen through the same store call as the row menu', async () => {
    await run('session-pin')
    await settle()
    expect(api.setPinned).toHaveBeenCalledWith('s1', true)
    expect(useSessions.getState().sessions.find((s) => s.id === 's1')!.pinned).toBe(1)
  })

  it('asks the sidebar to rename the session on screen', async () => {
    const onRenameSession = vi.fn()
    await run('session-rename', { onRenameSession })
    expect(onRenameSession).toHaveBeenCalledWith('s1')
  })

  it('deletes the session on screen only after the same confirmation as the row menu', async () => {
    await run('session-delete')
    expect(useConfirm.getState().opts).toMatchObject({ title: 'Delete "First"?', danger: true })
    act(() => useConfirm.getState().respond(false))
    await settle()
    expect(api.deleteSession).not.toHaveBeenCalled()
    await run('session-delete')
    act(() => useConfirm.getState().respond(true))
    await settle()
    expect(api.deleteSession).toHaveBeenCalledWith('s1')
    expect(api.deleteSession).toHaveBeenCalledTimes(1)
  })

  it('deletes the project on screen only after the same confirmation as the row menu', async () => {
    await run('project-delete')
    expect(useConfirm.getState().opts).toMatchObject({ title: 'Delete "Proj"?', danger: true })
    act(() => useConfirm.getState().respond(false))
    await settle()
    expect(api.deleteProject).not.toHaveBeenCalled()
    await run('project-delete')
    act(() => useConfirm.getState().respond(true))
    await settle()
    expect(api.deleteProject).toHaveBeenCalledWith('p1')
  })

  it('toggles the activity rail', async () => {
    useRail.setState({ open: false })
    await run('toggle-rail')
    expect(useRail.getState().open).toBe(true)
  })
})

// Task 5 — every other panel: a row's housekeeping (edit, delete, remove, mark read …) moved off the
// row into that row's RowMenu (⋯). They are NOT ⌘K entries: each acts on one row of a list, not on
// the session or project on screen, so the row is where it is found. Written out, like MOVED above,
// with the name of the test that opens the menu and uses the item (`<panel> › <menu> › <key>`).
const RM = 'components/RowMenusReachable.test.tsx'
const ROW_MENU_MOVES: { panel: string; control: string; menu: string; key: string; test: string }[] = [
  { panel: 'Inbox', control: 'Mark read (row button)', menu: 'Notification actions', key: 'mark-read', test: RM },
  { panel: 'Inbox', control: 'Remove ✕ (row button)', menu: 'Notification actions', key: 'remove', test: RM },
  { panel: 'Skills & memory', control: 'fact Edit (icon button)', menu: 'Fact actions', key: 'edit', test: RM },
  { panel: 'Skills & memory', control: 'fact Delete (icon button)', menu: 'Fact actions', key: 'delete', test: RM },
  { panel: 'Skills & memory', control: 'skill Edit (icon button)', menu: 'Skill actions', key: 'edit', test: RM },
  { panel: 'Skills & memory', control: 'skill Delete (icon button)', menu: 'Skill actions', key: 'delete', test: RM },
  { panel: 'Variables', control: 'Delete (icon button)', menu: 'Variable actions', key: 'delete', test: RM },
  { panel: 'Cron', control: 'Delete (icon button)', menu: 'Schedule actions', key: 'delete', test: RM },
  { panel: 'Processes', control: 'Remove from history (icon button)', menu: 'Process actions', key: 'remove', test: RM },
  { panel: 'Parts', control: 'Make default (row button)', menu: 'Part actions', key: 'make-default',
    test: 'components/PartsPanel.test.tsx' },
  { panel: 'Parts', control: 'Remove (row button)', menu: 'Part actions', key: 'remove', test: 'components/PartsPanel.test.tsx' },
  { panel: 'Parts', control: 'orientation Edit (card button)', menu: 'Orientation actions', key: 'edit',
    test: 'components/OrientationCard.test.tsx' },
  { panel: 'Parts', control: 'orientation Forget (card button)', menu: 'Orientation actions', key: 'forget',
    test: 'components/OrientationCard.test.tsx' },
  { panel: 'Repos', control: 'Review (row button)', menu: 'Repo actions', key: 'review', test: 'components/ReposPanel.test.tsx' },
  { panel: 'Repos', control: 'Sync (row button)', menu: 'Repo actions', key: 'sync', test: 'components/ReposPanel.test.tsx' },
  { panel: 'Repos', control: 'Remove repo (icon button)', menu: 'Repo actions', key: 'remove', test: 'components/ReposPanel.test.tsx' },
  { panel: 'MCP', control: 'Reconnect (row button)', menu: 'Server actions', key: 'reconnect', test: 'components/McpPanel.test.tsx' },
  { panel: 'MCP', control: 'Edit server (icon button)', menu: 'Server actions', key: 'edit', test: 'components/McpPanel.test.tsx' },
  { panel: 'MCP', control: 'Remove server (icon button)', menu: 'Server actions', key: 'remove', test: 'components/McpPanel.test.tsx' },
]

describe('the controls Task 5 moved into a row menu', () => {
  const FS = 'node:fs'
  const src = async (rel: string) => {
    const { readFileSync } = (await import(/* @vite-ignore */ FS)) as unknown as { readFileSync: (p: string, e: string) => string }
    const here = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
    return readFileSync(here.replace(/lib\/paletteRegistry\.test\.ts$/, rel), 'utf8')
  }

  it('each has a test that opens its row menu and uses it', async () => {
    for (const m of ROW_MENU_MOVES) {
      const name = `${m.panel} › ${m.menu} › ${m.key}`
      expect(await src(m.test), `${m.control} → no reachability test "${name}" in ${m.test}`).toContain(`'${name}'`)
    }
  })
})
