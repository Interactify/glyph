import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// What the source-control poll answers. Hoisted with the mock below, so a test can set it.
const scMock = vi.hoisted(() => ({ repos: [] as unknown[] }))
// Every other api call, by name and arguments, so a test can say WHICH endpoint a control reached.
const apiCalls = vi.hoisted(() => [] as unknown[][])
// Per-test answers for named api calls (checked before the generic empty answer).
const apiAnswers = vi.hoisted(() => ({} as Record<string, (...a: unknown[]) => unknown>))

// The app is mounted whole here, so its two edges have to be stopped at the door: the live event
// stream, and every network call. Nothing below asserts on either — what is under test is the wiring
// between the palette and the app's own state, which is pure.
// The connection's up/down callback, kept so a test can drop the line and bring it back.
const wsMock = vi.hoisted(() => ({ status: null as null | ((up: boolean) => void) }))
vi.mock('./lib/ws', () => ({
  connect: (_onEvent: unknown, onStatus?: (up: boolean) => void) => {
    wsMock.status = onStatus ?? null
    return { close: () => {}, send: () => {}, sendMessage: () => {} }
  },
}))
vi.mock('./lib/api', () => ({
  NO_PROJECT_ID: 'no-project',
  api: new Proxy({} as Record<string, unknown>, {
    // An empty ARRAY rather than an empty object: it answers both shapes a panel reads back — the
    // lists it maps over and the fields it destructures (which come back undefined either way).
    get: (_t, name: string) => (apiAnswers[name]
      ? (...args: unknown[]) => { apiCalls.push([name, ...args]); return Promise.resolve(apiAnswers[name](...args)) }
      : name === 'screenshotUrl'
      ? () => ''
      : name === 'sourceControl'
        ? () => Promise.resolve({ ok: true, repos: scMock.repos })
        : (...args: unknown[]) => { apiCalls.push([name, ...args]); return Promise.resolve([]) }),
  }),
}))

// jsdom has no 2D canvas and says so on stderr for every mount; the pixel field draws nothing
// without one (its own tests give it a fake context), so it is told plainly there is none.
HTMLCanvasElement.prototype.getContext = (() => null) as unknown as HTMLCanvasElement['getContext']

import App from './App'
import { useProjects } from './store/projects'
import { useSessions } from './store/sessions'
import { useSettings } from './store/settings'
import { useQueue } from './store/queue'
import { useLlmQueue } from './store/llmQueue'
import { useInbox } from './store/inbox'
import { useProcesses } from './store/processes'
import { useOverview } from './store/overview'
import { useGlobalStats } from './store/globalStats'
import { useModelStatus } from './store/modelStatus'
import { useKnowledge } from './store/knowledge'
import { useAuth } from './store/auth'
import { RAIL_CACHE_KEY, useRail } from './store/rail'
import { useApprovals } from './store/approvals'
import { usePasswords } from './store/passwords'
import { useVerify } from './store/verify'
import { useComposer, COMPOSER_DEFAULTS } from './store/composer'
import { useSessionState } from './store/sessionState'
import { useConfirm } from './store/confirm'
import { PALETTE_RECENT_KEY } from './lib/paletteRecent'
import { useNewChat } from './store/newChat'
import { useOpenChats } from './store/openChats'

const realSessionsLoad = useSessions.getState().load
const realProjectsLoad = useProjects.getState().load
const realOpenChatsLoad = useOpenChats.getState().load

// ⌘K remembers what was chosen last ("the last used first"); every test here starts with nothing
// remembered, so the list is in its default order unless the test chose something itself.
beforeEach(() => { try { localStorage.removeItem(PALETTE_RECENT_KEY) } catch { /* no storage */ } })

/** Replace a store's own loaders with no-ops. The panels fetch on mount; none of that is the
 *  subject here, and a store left to call the proxied api would fail on a shape it invented. */
function quiet(store: { setState: (patch: Record<string, unknown>) => void }, ...names: string[]) {
  const patch: Record<string, unknown> = {}
  for (const n of names) patch[n] = vi.fn(async () => ({}))
  store.setState(patch)
}

/** Render the whole app and let its mount-time reads land inside act. They are async (the source-
 *  control poll, the session's history, the pending prompts), and one that answers after a test's last
 *  line updates state outside act — the warnings that used to fill this file's output (final review M9). */
async function mount() {
  const r = render(<App />)
  await act(async () => { await new Promise((res) => setTimeout(res, 0)) })
  return r
}

const palette = () => screen.queryByRole('dialog', { name: /command palette/i })
// The palette's own field: the project's Settings tab has a combobox of its own (Thinking depth).
const input = () => within(screen.getByRole('dialog', { name: /command palette/i })).getByRole('combobox')

/** Open ⌘K, type, and take the top match — exactly the three keystrokes a person uses. */
function goTo(text: string) {
  fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
  fireEvent.change(input(), { target: { value: text } })
  fireEvent.keyDown(input(), { key: 'Enter' })
}

describe('the palette lands where it says it lands', () => {
  beforeEach(() => {
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
    quiet(useSessions, 'load')
      useProjects.setState({
      projects: [{ id: 'p1', name: 'Glyph', role: '' }],
      selectedId: 'p1',
    })
    useSessions.setState({ sessions: [], selectedId: null })
  })

  // The feature's own risk — "a destination that quietly goes nowhere" — one layer down. Three of
  // the palette's destinations are TABS inside the project panel, and the only thing that carries
  // them there is one line in App. `ProjectPanel`'s tab props are optional by design (that is what
  // kept its own tests unchanged), so deleting that line type-checks, and every one of them
  // silently lands on Parts instead. Nothing but a test that walks the whole path can see it.
  it('opens the project TAB a destination names, not just the project panel', async () => {
    await mount()
    goTo('project settings')
    expect(palette()).toBeNull()
    await waitFor(() =>
      expect(screen.getByText(/absolute path to this project's code/i)).toBeInTheDocument())
    // and it is really the Settings tab that is open, not the panel's default one underneath it
    expect(screen.queryByText(/one repository each/i)).not.toBeInTheDocument()
  })

  it('moves between two project tabs, so it is the destination steering and not one hard-coded tab', async () => {
    await mount()
    goTo('project settings')
    await waitFor(() =>
      expect(screen.getByText(/absolute path to this project's code/i)).toBeInTheDocument())
    goTo('dev env')
    expect(await screen.findByText(/no dev-environment services detected/i)).toBeInTheDocument()
  })

  // Redesign A3 Task 2: the panels that are not the first screen are chunks of their own. ⌘K and
  // the sidebar still land on them — through one lazy boundary, or two for a project tab (the
  // project panel and the tab are each their own chunk).
  it('lands on a lazily loaded panel from ⌘K (Cron jobs)', async () => {
    await mount()
    goTo('cron jobs')
    expect(await screen.findByText(/recurring tasks for the agent/i)).toBeInTheDocument()
    expect(document.querySelector('[data-panel-skeleton]')).toBeNull()
  })

  it('lands on a lazy tab inside the lazy project panel from ⌘K (Dev env)', async () => {
    await mount()
    goTo('dev env')
    expect(await screen.findByText(/no dev-environment services detected/i)).toBeInTheDocument()
    expect(document.querySelector('[data-panel-skeleton]')).toBeNull()
  })

  it('lands on a lazily loaded panel from the sidebar, and the panel arriving leaves focus where it was', async () => {
    await mount()
    const nav = screen.getByRole('navigation', { name: 'System' })
    const processes = within(nav).getByRole('button', { name: /^processes/i })
    processes.focus()
    fireEvent.click(processes)
    expect(await screen.findByText(/running background processes/i)).toBeInTheDocument()
    expect(document.querySelector('[data-panel-skeleton]')).toBeNull()
    expect(processes).toHaveFocus()
  })

  it("a lazily loaded panel's own autofocus still lands (Search)", async () => {
    // Search has no sidebar row any more (the sidebar's own field is the way in), so ⌘K takes it there.
    await mount()
    goTo('search')
    expect(await screen.findByText(/search across sessions/i)).toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByPlaceholderText('Search all conversations…'))
  })
})

// The shell (redesign Task 4): the motion choice is resolved once, at the top, and the field sits
// behind everything — one canvas that takes no clicks and says nothing to a screen reader.
describe('the shell', () => {
  beforeEach(() => {
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
    quiet(useSessions, 'load')
      useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }], selectedId: 'p1' })
    useSessions.setState({ sessions: [], selectedId: null })
    document.documentElement.removeAttribute('data-motion')
    document.documentElement.removeAttribute('data-theme')
  })

  // A phone opens the page far more often than a desktop and the prompt came with every load.
  it.each([['localhost', 1], ['mac.tail.ts.net', 0]])('asks for notification permission on %s: %i time(s)', async (host, times) => {
    const ask = vi.fn(() => Promise.resolve('granted'))
    vi.stubGlobal('Notification', Object.assign(function () {}, { permission: 'default', requestPermission: ask }))
    const real = window.location
    Object.defineProperty(window, 'location', { configurable: true, value: { ...real, hostname: host, href: real.href, pathname: real.pathname, search: '', hash: '' } })
    try {
      await mount()
      expect(ask).toHaveBeenCalledTimes(times)
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: real })
      vi.unstubAllGlobals()
    }
  })

  it('writes the loaded motion level on <html> once mounted', async () => {
    useSettings.setState((s) => ({ settings: { ...s.settings, ui_motion: 'reduced' } }))
    await mount()
    expect(document.documentElement.getAttribute('data-motion')).toBe('reduced')
    act(() => useSettings.setState((s) => ({ settings: { ...s.settings, ui_motion: undefined } })))
  })

  it('leaves <html data-motion> alone until Settings has loaded — main.tsx already set it', async () => {
    document.documentElement.setAttribute('data-motion', 'off')
    await mount()
    expect(document.documentElement.getAttribute('data-motion')).toBe('off')
  })

  it('applies the loaded theme on <html> once mounted (Task 5)', async () => {
    useSettings.setState((s) => ({ settings: { ...s.settings, ui_theme: 'nord' } }))
    await mount()
    expect(document.documentElement.getAttribute('data-theme')).toBe('nord')
  })

  it('puts the pixel field behind the shell, out of the way of clicks and screen readers', async () => {
    const { container } = await mount()
    const canvas = container.querySelector('canvas')
    expect(canvas).not.toBeNull()
    expect(canvas!.getAttribute('aria-hidden')).toBe('true')
    expect(canvas!.style.pointerEvents).toBe('none')
  })

  it('has the top bar and the status bar', async () => {
    await mount()
    expect(screen.getByRole('banner')).toBeInTheDocument()
    expect(screen.getByRole('contentinfo')).toBeInTheDocument()
  })
})

// Less chrome (redesign A2 Task 0, the person's own request). The git strip above the status bar
// is gone and what it held is one status-bar item; the right rail is hidden until asked for. Both
// stay reachable — from ⌘K, and the rail from ⌘. — and nothing that needs the person hides.
describe('less chrome', () => {
  const waitingRepo = {
    part: '', root: '/repo', branch: 'master', detached: false, upstream: 'origin/master', ahead: 0,
    remote: 'origin', unpublished: 0, commits: [], message: 'chore: update 2 files',
    files: [{ code: 'M', path: 'src/App.tsx' }, { code: '??', path: 'notes.md' }],
    set_aside: [{ token: 'aec6b12a', ref: 'stash@{0}', message: 'glyph-set-aside aec6b12a' }],
  }

  beforeEach(() => {
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
    quiet(useSessions, 'load')
      useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }], selectedId: 'p1' })
    useSessions.setState({ sessions: [], selectedId: null })
    try { localStorage.removeItem(RAIL_CACHE_KEY) } catch { /* no storage */ }
    useRail.setState({ open: false, seen: [] })
    useApprovals.setState({ pending: [] })
    usePasswords.setState({ pending: [] })
    useVerify.setState({ escalations: [] })
    scMock.repos = [waitingRepo]
  })

  const banner = () => screen.getByRole('banner')
  const railToggle = () => within(banner()).getByRole('button', { name: 'Activity' })
  const rail = () => screen.queryByRole('complementary', { name: 'Activity' })
  const scItem = () => within(screen.getByRole('contentinfo')).findByRole('button', { name: /^source control/i })

  it('has no git strip in the layout — source control is one item inside the status bar', async () => {
    await mount()
    await scItem()
    for (const el of document.querySelectorAll('[aria-label^="Source control"]')) {
      expect(screen.getByRole('contentinfo').contains(el)).toBe(true)
    }
    expect(screen.queryByRole('region', { name: /source control/i })).toBeNull()
  })

  it('opens the source-control popover on "Commit changes…" from ⌘K, with Commit in it', async () => {
    await mount()
    await scItem()
    goTo('commit changes')
    const pop = screen.getByRole('dialog', { name: 'Source control' })
    expect(within(pop).getByRole('button', { name: /commit to master/i })).toBeInTheDocument()
  })

  it('opens it on "Set aside changes…" from ⌘K, with Set aside in it', async () => {
    await mount()
    await scItem()
    goTo('set aside changes')
    const pop = screen.getByRole('dialog', { name: 'Source control' })
    expect(within(pop).getByRole('button', { name: /^set aside$/i })).toBeInTheDocument()
  })

  it('offers "Put back …" per set-aside entry from ⌘K, opening it with Put back in it', async () => {
    await mount()
    await scItem()
    goTo('put back stash')
    const pop = screen.getByRole('dialog', { name: 'Source control' })
    expect(within(pop).getByRole('button', { name: /put back/i })).toBeInTheDocument()
  })

  it('does not list the source-control entries when nothing is waiting', async () => {
    scMock.repos = [{ ...waitingRepo, files: [], set_aside: [] }]
    await mount()
    await act(async () => {})
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'commit changes' } })
    expect(screen.queryByRole('option', { name: /commit changes/i })).toBeNull()
  })

  it('keeps the rail closed by default', async () => {
    await mount()
    expect(rail()).toBeNull()
    expect(railToggle()).toHaveAttribute('aria-expanded', 'false')
  })

  it('opens and closes the rail from the top bar\'s toggle', async () => {
    await mount()
    fireEvent.click(railToggle())
    expect(rail()).toBeInTheDocument()
    fireEvent.click(railToggle())
    expect(rail()).toBeNull()
  })

  it('opens and closes the rail from ⌘K, which names the shortcut', async () => {
    await mount()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'toggle activity rail' } })
    expect(screen.getByRole('option', { name: /toggle activity rail/i }).textContent).toMatch(/(⌘\.|Ctrl \.)/)
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(rail()).toBeInTheDocument()
    goTo('toggle activity rail')
    expect(rail()).toBeNull()
  })

  it('opens and closes the rail on ⌘. / Ctrl .', async () => {
    await mount()
    fireEvent.keyDown(document.body, { key: '.', metaKey: true })
    expect(rail()).toBeInTheDocument()
    fireEvent.keyDown(document.body, { key: '.', ctrlKey: true })
    expect(rail()).toBeNull()
  })

  it('remembers the rail being open for the next load', async () => {
    await mount()
    fireEvent.click(railToggle())
    expect(localStorage.getItem(RAIL_CACHE_KEY)).toBe('open')
  })

  it('opens the rail by itself for a new prompt and badges the toggle; closing holds until the next', async () => {
    await mount()
    act(() => useApprovals.getState().add({ id: 'a1', command: 'rm -rf build' }))
    expect(rail()).toBeInTheDocument()
    expect(within(banner()).getByTestId('rail-needs-you').textContent).toContain('1')
    fireEvent.click(railToggle())
    expect(rail()).toBeNull()
    act(() => useApprovals.setState((s) => ({ pending: [...s.pending] })))
    expect(rail()).toBeNull()
    act(() => usePasswords.getState().add({ id: 'p1', prompt: 'sudo password for alice' }))
    expect(rail()).toBeInTheDocument()
    expect(within(banner()).getByTestId('rail-needs-you').textContent).toContain('2')
  })

  // Before, "View all" closed the phone drawer and left the desktop column alone. One open state for
  // both widths now; the desktop half of that must not change.
  it('keeps the rail open on a desktop when a link in it is followed, and closes the phone drawer', async () => {
    const mm = (matches: boolean) => vi.fn(() => ({
      matches, addEventListener: () => {}, removeEventListener: () => {},
    }) as unknown as MediaQueryList)
    const original = window.matchMedia
    window.matchMedia = mm(true)
    const { unmount } = await mount()
    fireEvent.click(railToggle())
    fireEvent.click(within(rail()!).getAllByRole('button', { name: 'View all' })[1])
    expect(rail()).toBeInTheDocument()
    unmount()
    window.matchMedia = mm(false)
    await mount()
    fireEvent.click(within(rail()!).getAllByRole('button', { name: 'View all' })[1])
    expect(rail()).toBeNull()
    window.matchMedia = original
  })
})

// The composer's toggles left its row (redesign A2 Task 2). Each is reachable two ways from the
// whole app — a `/` command typed into the composer and a ⌘K entry under "Toggles" — and both go
// through the same function the chip called: the same endpoint for the session's two switches, the
// same send path for what travels with a message. While one is ON it is a pill in the composer.
describe('the composer\'s toggles, from / and from ⌘K', () => {
  beforeEach(() => {
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
    quiet(useSessions, 'load')
      useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }], selectedId: 'p1' })
    useSessions.setState({
      sessions: [{ id: 's1', project_id: 'p1', title: 'T', status: 'idle', pinned: 0 }], selectedId: 's1',
    })
    useSessionState.setState({ slices: {} })
    useComposer.setState({ ...COMPOSER_DEFAULTS })
    useApprovals.setState({ pending: [] })
    scMock.repos = []
    apiCalls.length = 0
  })

  const field = () => screen.findByRole('textbox', { name: /message to glyph/i })
  /** Type a line into the composer and press Enter — what a person does. */
  async function slash(text: string) {
    const f = await field()
    fireEvent.change(f, { target: { value: text } })
    fireEvent.keyDown(f, { key: 'Enter' })
    await act(async () => {})
  }
  const pill = (name: RegExp) => screen.queryByRole('button', { name })
  const called = (name: string) => apiCalls.filter((c) => c[0] === name).map((c) => c.slice(1))
  const notes = () => useSessionState.getState().get('s1').messages
    .filter((m) => m.role === 'note').map((m) => m.content)
  /** The ⌘K row a toggle is listed as, by its stable id, after typing `query`. */
  function paletteRow(query: string, id: string) {
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: query } })
    const row = document.getElementById(`command-${id}`)
    expect(row).not.toBeNull()
    expect(screen.getByRole('group', { name: 'Toggles' }).contains(row)).toBe(true)
    return row!
  }
  async function viaPalette(query: string, id: string) {
    fireEvent.click(paletteRow(query, id))
    await act(async () => {})
  }

  it('/approve-all on|off and ⌘K toggle-approve-all both reach the auto-approve endpoint', async () => {
    await mount()
    await slash('/approve-all on')
    expect(called('setAutoApprove')).toEqual([['s1', true]])
    expect(pill(/turn off approve all/i)).toBeInTheDocument()
    await slash('/approve-all off')
    expect(called('setAutoApprove')).toEqual([['s1', true], ['s1', false]])
    expect(pill(/turn off approve all/i)).toBeNull()
    await viaPalette('approve all', 'toggle-approve-all')
    expect(called('setAutoApprove').at(-1)).toEqual(['s1', true])
    expect(pill(/turn off approve all/i)).toBeInTheDocument()
    await viaPalette('approve all', 'toggle-approve-all')
    expect(called('setAutoApprove').at(-1)).toEqual(['s1', false])
    expect(pill(/turn off approve all/i)).toBeNull()
    // and none of it was sent to the agent as a message
    expect(called('enqueueTask')).toEqual([])
  })

  it('/plan-mode on|off and ⌘K toggle-plan-mode both reach the plan-mode endpoint', async () => {
    await mount()
    await slash('/plan-mode on')
    expect(called('setPlanMode')).toEqual([['s1', true]])
    expect(pill(/turn off plan mode/i)).toBeInTheDocument()
    await slash('/plan-mode off')
    expect(pill(/turn off plan mode/i)).toBeNull()
    await viaPalette('plan mode', 'toggle-plan-mode')
    expect(called('setPlanMode').at(-1)).toEqual(['s1', true])
    expect(pill(/turn off plan mode/i)).toBeInTheDocument()
    await viaPalette('plan mode', 'toggle-plan-mode')
    expect(called('setPlanMode').at(-1)).toEqual(['s1', false])
    expect(called('enqueueTask')).toEqual([])
  })

  it('/verify on|off and ⌘K toggle-verify both set what the next message carries', async () => {
    await mount()
    await slash('/verify on')
    expect(pill(/turn off verify/i)).toBeInTheDocument()
    await slash('check the build')
    expect(called('enqueueTask').at(-1)!.slice(0, 6)).toEqual(['s1', 'check the build', '', false, 'grundig', true])
    await viaPalette('verify', 'toggle-verify')
    expect(pill(/turn off verify/i)).toBeNull()
    await slash('and again')
    expect(called('enqueueTask').at(-1)![5]).toBe(false)
    await viaPalette('verify', 'toggle-verify')
    expect(pill(/turn off verify/i)).toBeInTheDocument()
    await slash('/verify off')
    expect(pill(/turn off verify/i)).toBeNull()
  })

  it('/think <level> and ⌘K toggle-think-<level> both set the effort the next message carries', async () => {
    await mount()
    await slash('/think high')
    expect(pill(/turn off think/i)!.textContent).toMatch(/think · high/)
    await slash('go')
    expect(called('enqueueTask').at(-1)!.slice(0, 3)).toEqual(['s1', 'go', 'high'])
    await viaPalette('think low', 'toggle-think-low')
    expect(pill(/turn off think/i)!.textContent).toMatch(/think · low/)
    await viaPalette('think inherit', 'toggle-think-inherit')
    expect(pill(/turn off think/i)).toBeNull()
    await slash('/think high')
    await slash('/think inherit')
    expect(pill(/turn off think/i)).toBeNull()
    for (const level of ['off', 'low', 'medium', 'high']) {
      paletteRow(`think ${level}`, `toggle-think-${level}`)
      fireEvent.keyDown(input(), { key: 'Escape' })
    }
  })

  it('⌘K toggle-deep-research arms the next message, as the chip did, and send disarms it', async () => {
    await mount()
    await field()
    await viaPalette('deep research', 'toggle-deep-research')
    expect(pill(/turn off deep research/i)).toBeInTheDocument()
    await slash('how do other tools cache models?')
    expect(called('enqueueTask').at(-1)!.slice(0, 5)).toEqual(['s1', 'how do other tools cache models?', '', true, 'grundig'])
    expect(pill(/turn off deep research/i)).toBeNull()
  })

  it('/research <question> starts deep research on that question, the way the chip plus send did', async () => {
    await mount()
    await slash('/research how do other tools cache models?')
    expect(called('enqueueTask')).toEqual([
      ['s1', 'how do other tools cache models?', '', true, 'grundig', false, undefined, undefined],
    ])
    const users = useSessionState.getState().get('s1').messages.filter((m) => m.role === 'user')
    expect(users.map((m) => m.content)).toEqual(['how do other tools cache models?'])
  })

  it('says how to use a command it cannot read, and sends nothing', async () => {
    await mount()
    await slash('/verify maybe')
    await slash('/think ultra')
    await slash('/research ')  // the trailing space: on a bare "/research" Enter completes the name
    expect(notes()).toEqual([
      'Usage: /verify on|off',
      expect.stringMatching(/^Usage: \/think <level>/),
      'Usage: /research <question>',
    ])
    expect(called('enqueueTask')).toEqual([])
  })

  it('lists the new commands in /help', async () => {
    await mount()
    await slash('/help')
    for (const c of ['/think', '/approve-all', '/plan-mode', '/verify', '/research']) {
      expect(notes().at(-1)).toContain(c)
    }
  })

  it('does not list the toggles when no session is open', async () => {
    useSessions.setState({ sessions: [], selectedId: null })
    await mount()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'verify' } })
    expect(document.getElementById('command-toggle-verify')).toBeNull()
  })
})

describe('the composer\'s toggles act on the session on screen', () => {
  beforeEach(() => {
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
    quiet(useSessions, 'load')
      useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }], selectedId: 'p1' })
    useSessions.setState({ sessions: [
      { id: 'A', project_id: 'p1', title: 'A', status: 'idle', pinned: 0 },
      { id: 'B', project_id: 'p1', title: 'B', status: 'idle', pinned: 0 },
    ], selectedId: 'A' })
    useSessionState.setState({ slices: {} })
    useComposer.setState({ ...COMPOSER_DEFAULTS })
    scMock.repos = []
    apiCalls.length = 0
  })

  async function send(text: string) {
    const f = await screen.findByRole('textbox', { name: /message to glyph/i })
    fireEvent.change(f, { target: { value: text } })
    fireEvent.keyDown(f, { key: 'Enter' })
    await act(async () => {})
  }
  const enqueued = () => apiCalls.filter((c) => c[0] === 'enqueueTask').map((c) => c.slice(1, 7))

  it('arms deep research and a think level in A from / and ⌘K; B sends none of it; A still has them', async () => {
    await mount()
    await send('/think high')
    goTo('deep research')
    expect(screen.getByRole('button', { name: /turn off deep research/i })).toBeInTheDocument()
    await act(async () => { useSessions.getState().select('B') })
    expect(screen.queryByRole('button', { name: /turn off deep research/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /turn off think/i })).toBeNull()
    // ⌘K speaks for B now: arming verify there leaves A's verify alone
    goTo('verify')
    await send('in B')
    expect(enqueued().at(-1)).toEqual(['B', 'in B', '', false, 'grundig', true])
    await act(async () => { useSessions.getState().select('A') })
    await send('in A')
    expect(enqueued().at(-1)).toEqual(['A', 'in A', 'high', true, 'grundig', false])
  })
})

// Redesign A2 Task 4: ⌘K is the home of every non-decision action. Task 3 moved the sidebar's hover
// buttons into RowMenus; ⌘K reaches the same four, acting on the session / project on screen.
describe('⌘K acts on the session and the project on screen', () => {
  beforeEach(() => {
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load', 'delete')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
    quiet(useSessions, 'load')
      useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '', session_count: 2 }], selectedId: 'p1' })
    useSessions.setState({ sessions: [
      { id: 's1', project_id: 'p1', title: 'First', status: 'idle', pinned: 0 },
      { id: 's2', project_id: 'p1', title: 'Second', status: 'idle', pinned: 0 },
    ], selectedId: 's1', renaming: null })
    // The sidebar lists the open chats (its rename editor is the row's own), read on mount.
    apiAnswers.getOpenChats = () => useSessions.getState().sessions.map((x) => ({ ...x, project_name: 'Glyph', project_hidden: 0 }))
    useSessionState.setState({ slices: {} })
    useComposer.setState({ ...COMPOSER_DEFAULTS })
    useConfirm.setState({ open: false, opts: null, resolve: null, checked: false })
    scMock.repos = []
    apiCalls.length = 0
  })
  afterEach(() => { delete apiAnswers.getOpenChats })
  const called = (name: string) => apiCalls.filter((c) => c[0] === name).map((c) => c.slice(1))
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
  /** The ⌘K row, by its stable id, after typing `query` — and the group it is listed under. */
  function row(query: string, id: string, group: string) {
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: query } })
    const r = document.getElementById(`command-${id}`)
    expect(r, `${id} is not in ⌘K for "${query}"`).not.toBeNull()
    expect(screen.getByRole('group', { name: group }).contains(r)).toBe(true)
    return r!
  }

  it('groups the palette Session, Project (by its name), Go to, Toggles, Settings', async () => {
    await mount()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(screen.getAllByRole('group').map((g) => g.getAttribute('aria-label')))
      .toEqual(['Session', 'Glyph', 'Go to', 'Toggles', 'Settings'])
    expect(palette()).toHaveClass('g-glitch-in')
  })

  it('pins, then unpins, the session on screen (RowMenu `pin`)', async () => {
    await mount()
    fireEvent.click(row('pin', 'session-pin', 'Session'))
    await settle()
    expect(called('setPinned')).toEqual([['s1', true]])
    expect(row('unpin', 'session-pin', 'Session')).toHaveTextContent('Unpin session')
    fireEvent.click(document.getElementById('command-session-pin')!)
    await settle()
    expect(called('setPinned').at(-1)).toEqual(['s1', false])
  })

  it('renames the session on screen in the sidebar row’s own editor (RowMenu `rename`)', async () => {
    await mount()
    fireEvent.click(row('rename', 'session-rename', 'Session'))
    const field = await screen.findByDisplayValue('First')
    expect(field).toHaveFocus()
    fireEvent.change(field, { target: { value: 'Renamed' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    await settle()
    expect(called('renameSession')).toEqual([['s1', 'Renamed']])
    expect(useSessions.getState().renaming).toBeNull()
  })

  it('deletes the session on screen after the same confirmation (RowMenu `delete`)', async () => {
    await mount()
    fireEvent.click(row('delete session', 'session-delete', 'Session'))
    expect(await screen.findByText('Delete "First"?')).toBeInTheDocument()
    expect(called('deleteSession')).toEqual([])
    act(() => useConfirm.getState().respond(true))
    await settle()
    expect(called('deleteSession')).toEqual([['s1']])
  })

  it('deletes the project on screen after the same confirmation (RowMenu `delete-project`)', async () => {
    await mount()
    fireEvent.click(row('delete project', 'project-delete', 'Glyph'))
    expect(await screen.findByText('Delete "Glyph"?')).toBeInTheDocument()
    act(() => useConfirm.getState().respond(true))
    await settle()
    expect(useProjects.getState().delete).toHaveBeenCalledWith('p1')
  })

  it('lists the source-control entries under the project', async () => {
    scMock.repos = [{
      part: '', root: '/r', branch: 'master', detached: false, upstream: 'origin/master', ahead: 0,
      remote: 'origin', unpublished: 0, commits: [], files: [{ code: 'M', path: 'a.ts' }], message: '',
    }]
    await mount()
    await waitFor(() => expect(screen.getByRole('button', { name: /^source control/i })).toBeInTheDocument())
    row('commit', 'sc-commit:/r', 'Glyph')
  })

  // Review fix: a project with no open chat has no row, and so no badge to its page.
  it('opens a project’s page from ⌘K "Open project: <name>", with or without an open chat', async () => {
    useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }, { id: 'p2', name: 'Tetris', role: '' }] } as never)
    await mount()
    fireEvent.click(row('tetris', 'open-project:p2', 'Go to'))
    await settle()
    expect(useProjects.getState().selectedId).toBe('p2')
    expect(await screen.findByText(/one repository each/i)).toBeInTheDocument()
  })

  it('opens a project’s page from its name on the Overview', async () => {
    useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }, { id: 'p2', name: 'Tetris', role: '' }] } as never)
    useOverview.setState({ paused: false, projects: [{ id: 'p2', name: 'Tetris', running: [], queued: 0 }] } as never)
    await mount()
    fireEvent.click(within(screen.getByRole('navigation', { name: 'System' })).getByRole('button', { name: /^overview/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'Tetris' }))
    await settle()
    expect(useProjects.getState().selectedId).toBe('p2')
    expect(await screen.findByText(/one repository each/i)).toBeInTheDocument()
  })

  // The visible way to delete a project, on every width (⌘K has no button on a phone).
  it('deletes a project from its Overview card’s menu, after the same confirmation', async () => {
    useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }, { id: 'p2', name: 'Tetris', role: '' }] } as never)
    useOverview.setState({ paused: false, projects: [
      { id: 'p2', name: 'Tetris', running: [], queued: 0 },
      { id: 'no-project', name: 'No project', running: [], queued: 0 },
    ] } as never)
    await mount()
    fireEvent.click(within(screen.getByRole('navigation', { name: 'System' })).getByRole('button', { name: /^overview/i }))
    const card = (await screen.findByRole('button', { name: 'Tetris' })).closest('section') as HTMLElement
    fireEvent.click(within(card).getByRole('button', { name: 'Project actions' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Delete project/ }))
    expect(await screen.findByText('Delete "Tetris"?')).toBeInTheDocument()
    act(() => useConfirm.getState().respond(true))
    await settle()
    expect(useProjects.getState().delete).toHaveBeenCalledWith('p2')
    // the hidden project's card has no menu: it cannot be deleted
    const hidden = screen.getByText('No project').closest('section') as HTMLElement
    expect(within(hidden).queryByRole('button', { name: 'Project actions' })).toBeNull()
  })

  // The hidden project has no page: a No-project chat on screen must not reach one through ⌘K.
  it('with a No-project chat on screen, ⌘K offers no Project page and the view shows none', async () => {
    window.history.replaceState(null, '', '/')     // an earlier test's chat is in the address bar
    useProjects.setState({ selectedId: 'no-project' } as never)
    useSessions.setState({ sessions: [{ id: 'n1', project_id: 'no-project', title: 'Plain', status: 'idle', pinned: 0 }], selectedId: 'n1' } as never)
    apiAnswers.getOpenChats = () => [{ id: 'n1', project_id: 'no-project', title: 'Plain', status: 'idle', pinned: 0, project_name: 'No project', project_hidden: 1 }]
    await mount()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'project' } })
    expect(document.getElementById('command-project')).toBeNull()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    // and if the view is reached anyway (a stale tab, an old link), it is an empty state, not a page
    fireEvent.click(row('glyph', 'open-project:p1', 'Go to'))
    await settle()
    expect(await screen.findByText(/one repository each/i)).toBeInTheDocument()
    act(() => useProjects.getState().select('no-project'))
    await settle()
    expect(screen.queryByText(/one repository each/i)).not.toBeInTheDocument()
    expect(screen.getByText('No project page')).toBeInTheDocument()
  })

  it('offers no Rename session… when the session on screen is a done chat (no row to edit)', async () => {
    apiAnswers.getOpenChats = () => [{ ...useSessions.getState().sessions[1], project_name: 'Glyph', project_hidden: 0 }]
    await mount()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'rename' } })
    expect(document.getElementById('command-session-rename')).toBeNull()
    expect(useSessions.getState().renaming).toBeNull()
  })

  // Review fix: two stores hold a chat's pin — ⌘K reads useSessions, the sidebar row useOpenChats.
  it('a pin from ⌘K shows on the sidebar row, and a pin from the row flips ⌘K’s label', async () => {
    await mount()
    const sidebarRow = (title: string) =>
      within(document.querySelector('[data-session-list]') as HTMLElement).getByText(title).closest('[data-session-row]') as HTMLElement
    fireEvent.click(row('pin', 'session-pin', 'Session'))
    await settle()
    expect(sidebarRow('First').querySelector('[data-pinned]')).not.toBeNull()
    // the other direction, for the second chat once it is the one on screen
    act(() => useSessions.getState().select('s2'))
    fireEvent.click(within(sidebarRow('Second')).getByRole('button', { name: 'Session actions' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Pin' }))
    await settle()
    expect(row('unpin', 'session-pin', 'Session')).toHaveTextContent('Unpin session')
  })

  it('offers none of the session’s actions with no session open', async () => {
    // No session at all: with one in the project, App opens the first once its read settles.
    useSessions.setState({ sessions: [], selectedId: null })
    await mount()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    for (const id of ['session-pin', 'session-rename', 'session-delete']) {
      expect(document.getElementById(`command-${id}`)).toBeNull()
    }
  })

  // "The last used first" through the whole app: what was chosen leads the list next time.
  it('leads with what was used last', async () => {
    await mount()
    fireEvent.click(row('pin', 'session-pin', 'Session'))
    await settle()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    const groups = screen.getAllByRole('group')
    expect(groups[0]).toHaveAttribute('aria-label', 'Recent')
    expect(within(groups[0]).getAllByRole('option').map((o) => o.id)).toEqual(['command-session-pin'])
  })
})

// Final review I2 + I3: after a project switch, ⌘K, the sidebar's ◆, the rail's badge and its cards
// speak for the session now on screen. Clicking a project in the sidebar shows the PROJECT view, so
// the chat pane (and its composer) unmounts while App selects that project's session — whatever was
// kept in sync only by the pane's own mount goes stale right there.
describe('what follows the session on screen across a project switch', () => {
  const A = { id: 'A', project_id: 'p1', title: 'Alpha chat', status: 'idle', pinned: 0, auto_approve: 0, plan_mode: 0 }
  const B = { id: 'B', project_id: 'p2', title: 'Beta chat', status: 'idle', pinned: 0, auto_approve: 1, plan_mode: 1 }

  beforeEach(() => {
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
      // The project's sessions as the server has them, one project at a time.
    useSessions.setState({
      load: vi.fn(async (pid: string) => { useSessions.setState({ sessions: [A, B].filter((s) => s.project_id === pid) }) }),
      sessions: [A], selectedId: 'A', renaming: null,
    })
    useProjects.setState({ projects: [{ id: 'p1', name: 'Alpha', role: '' }, { id: 'p2', name: 'Beta', role: '' }], selectedId: 'p1' })
    useSessionState.setState({ slices: {} })
    useComposer.setState({ ...COMPOSER_DEFAULTS })
    useApprovals.setState({ pending: [] })
    usePasswords.setState({ pending: [] })
    useVerify.setState({ escalations: [], session: null })
    useRail.setState({ open: false, seen: [] })
    // Every open chat, across both projects, is a row in the sidebar.
    apiAnswers.getOpenChats = () => [
      { ...A, project_name: 'Alpha', project_hidden: 0 }, { ...B, project_name: 'Beta', project_hidden: 0 },
    ]
    scMock.repos = []
    apiCalls.length = 0
  })
  afterEach(() => { delete apiAnswers.getOpenChats })
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
  // The project switcher is gone: a chat row's project badge/name is the way to a project's page.
  const projectRow = (name: string) => screen.getAllByRole('button', { name: `Open project ${name}` })[0]
  const chatRow = (title: string) =>
    within(document.querySelector('[data-session-list]') as HTMLElement).getByText(title).closest('[data-session-row]') as HTMLElement
  // The project view has comboboxes of its own; the palette's field is the one inside the palette.
  const field = () => within(palette()!).getByRole('combobox')
  function paletteLabel(query: string, id: string) {
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(field(), { target: { value: query } })
    return document.getElementById(`command-${id}`)!.textContent
  }

  it('⌘K reads approve all and plan mode from the session now on screen, and acts on it', async () => {
    await mount()
    await screen.findByRole('textbox', { name: /message to glyph/i })   // in A's chat
    fireEvent.click(projectRow('Beta'))
    await settle()
    expect(useSessions.getState().selectedId).toBe('B')
    expect(screen.queryByRole('textbox', { name: /message to glyph/i })).toBeNull()   // the composer is gone
    expect(paletteLabel('approve all', 'toggle-approve-all')).toMatch(/Approve all: turn off/)
    fireEvent.keyDown(field(), { key: 'Escape' })
    expect(paletteLabel('plan mode', 'toggle-plan-mode')).toMatch(/Plan mode: turn off/)
    // choosing it turns B's OFF — the first time, not the second
    fireEvent.click(document.getElementById('command-toggle-plan-mode')!)
    await settle()
    expect(apiCalls.filter((c) => c[0] === 'setPlanMode').map((c) => c.slice(1))).toEqual([['B', false]])
    expect(paletteLabel('plan mode', 'toggle-plan-mode')).toMatch(/Plan mode: turn on/)
  })

  // Final review M14: the Settings default for verify is followed by App, so ⌘K knows it while the
  // composer is off screen — and a choice made there is not wiped when the composer mounts again.
  it('⌘K follows the verify default while the composer is off screen, and keeps a choice made there', async () => {
    await mount()
    await screen.findByRole('textbox', { name: /message to glyph/i })   // A's chat, default off
    fireEvent.click(projectRow('Alpha'))                                 // the project view
    await settle()
    expect(screen.queryByRole('textbox', { name: /message to glyph/i })).toBeNull()
    // the default is turned on (Settings saved) while no composer is on screen
    await act(async () => { useSettings.setState((s) => ({ settings: { ...s.settings, verify_before_done: true } })) })
    expect(paletteLabel('verify', 'toggle-verify')).toMatch(/Verify: turn off/)
    // turned off from ⌘K, it stays off when the composer mounts again
    fireEvent.click(document.getElementById('command-toggle-verify')!)
    await settle()
    fireEvent.click(chatRow('Alpha chat'))
    await settle()
    expect(await screen.findByRole('textbox', { name: /message to glyph/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /turn off verify/i })).toBeNull()
    act(() => useSettings.setState((s) => ({ settings: { ...s.settings, verify_before_done: false } })))
  })

  it('shows no ◆, rail badge or escalation card of the session it left', async () => {
    await mount()
    await screen.findByRole('textbox', { name: /message to glyph/i })
    await act(async () => { useVerify.getState().addEscalation({ id: 'e1', feedback: 'A was rejected' }) })
    expect(within(screen.getByRole('banner')).queryByTestId('rail-needs-you')).not.toBeNull()   // A's, while on A
    fireEvent.click(projectRow('Beta'))
    await settle()
    expect(useSessions.getState().selectedId).toBe('B')
    expect(screen.queryByRole('img', { name: 'needs you' })).toBeNull()
    // The project page is on screen now, and its Parts panel has a <header> of its own; jsdom calls
    // that a banner too, so take the app's top bar — the first one in the document.
    expect(within(screen.getAllByRole('banner')[0]).queryByTestId('rail-needs-you')).toBeNull()
    // and opening B's chat does not bring A's card back into the rail
    fireEvent.click(chatRow('Beta chat'))   // B's row in the sidebar
    await settle()
    useRail.getState().setOpen(true)
    await settle()
    expect(screen.queryByText(/verification rejected/i)).toBeNull()
    expect(screen.queryByText('A was rejected')).toBeNull()
  })
})

// Cleanup V2: a phone-width visual pass found the page blank below the mobile top bar with no
// session selected — desktop showed "No session selected" and the disabled composer. Master
// (frontend/src/App.tsx on master, and the ConversationPane/Composer it renders) never guards
// either behind a `md:` breakpoint: the header text and the composer are unconditional on
// `disabled`, at any width, and the content region carries no entrance animation that could hide
// them for a moment after mount. This locks that in at a narrow viewport.
describe('the no-session empty state at phone width (V2)', () => {
  beforeEach(() => {
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
    quiet(useSessions, 'load')
      useProjects.setState({ projects: [{ id: 'p1', name: 'Glyph', role: '' }], selectedId: 'p1' })
    useSessions.setState({ sessions: [], selectedId: null })
    // Below md: matchMedia(WIDE_QUERY) reports no match, as store/rail.ts's isWide() reads it.
    Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 375 })
    window.matchMedia = ((q: string) => ({
      matches: false, media: q, onchange: null,
      addListener: () => {}, removeListener: () => {},
      addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
    })) as unknown as typeof window.matchMedia
  })

  it('shows the header line and the disabled composer, not a blank page', async () => {
    await mount()
    expect(screen.getByText('No session selected')).toBeInTheDocument()
    const composer = screen.getByPlaceholderText('Select or create a session first…')
    expect(composer).toBeInTheDocument()
    expect(composer).toBeDisabled()
    // Neither sits behind an entrance clip: the mechanism the visual pass most plausibly caught
    // mid-animation (App.tsx's content wrapper no longer carries g-boot).
    expect(composer.closest('.g-boot')).toBeNull()
    expect(screen.getByText('No session selected').closest('.g-boot')).toBeNull()
  })
})

// The New chat dialog hands App's real `openSession` a project and a session; whichever project the
// person is on, the session that ends up on screen has to be the one just made.
describe('the New chat dialog opens the chat it made', () => {
  const sess = (id: string, pid: string) => ({ id, title: id, project_id: pid, pinned: 0, status: 'idle' })
  const server: Record<string, ReturnType<typeof sess>[]> = {}

  beforeEach(() => {
    for (const n of [useAuth, useSettings, useGlobalStats, useQueue, useLlmQueue, useInbox, useProcesses, useOverview, useKnowledge]) quiet(n as never, 'checkStatus', 'load')
    quiet(useProjects, 'load')
    quiet(useModelStatus, 'refresh')
    // The app writes the open chat into the address bar and reads it back on mount.
    window.history.replaceState(null, '', '/')
    useSessions.setState({ load: realSessionsLoad, sessions: [], selectedId: null })
    useProjects.setState({ projects: [{ id: 'a', name: 'Alpha', role: '' }], selectedId: 'a' } as never)
    server.a = [sess('old', 'a')]
    apiAnswers.getSessions = (pid) => [...(server[pid as string] ?? [])]
    apiAnswers.createSession = (pid) => {
      const n = sess('fresh', pid as string)
      server[pid as string] = [...(server[pid as string] ?? []), n]
      return n
    }
    apiAnswers.createProject = (name) => { server.z = []; return { id: 'z', name, role: '' } }
  })

  const deferred = <T,>() => {
    let resolve!: (v: T) => void
    const promise = new Promise<T>((r) => { resolve = r })
    return { promise, resolve }
  }
  const pickRow = async (name: string) => {
    act(() => useNewChat.getState().open('pick'))
    fireEvent.click(await screen.findByRole('option', { name }))
  }
  const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
  const withProjects = () => {
    server.b = [sess('b-old', 'b')]; server.c = [sess('c-old', 'c')]
    useProjects.setState({ projects: [
      { id: 'a', name: 'Alpha', role: '' }, { id: 'b', name: 'Beta', role: '' }, { id: 'c', name: 'Gamma', role: '' },
    ], selectedId: 'a' } as never)
  }

  afterEach(() => { for (const k of Object.keys(apiAnswers)) delete apiAnswers[k] })

  it('current project → the new session is selected', async () => {
    await mount()
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('old'))
    act(() => useNewChat.getState().open('pick'))
    fireEvent.click(await screen.findByRole('option', { name: 'Alpha' }))
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('fresh'))
    expect(useSessions.getState().sessions.map((x) => x.id)).toContain('fresh')
  })

  it('new project → the new session is selected', async () => {
    await mount()
    act(() => useNewChat.getState().open('pick'))
    fireEvent.click(await screen.findByRole('option', { name: '+ New project…' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Zed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(useProjects.getState().selectedId).toBe('z'))
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('fresh'))
    expect(useSessions.getState().sessions.map((x) => x.id)).toEqual(['fresh'])
  })

  it('openSession reads the live selection, not the one the dialog was clicked under', async () => {
    withProjects()
    await mount()
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('old'))
    const made = deferred<unknown>()
    apiAnswers.createSession = () => made.promise
    await pickRow('Alpha')
    act(() => useProjects.getState().select('b'))
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('b-old'))
    server.a.push(sess('fresh', 'a'))
    await act(async () => { made.resolve(sess('fresh', 'a')) })
    await waitFor(() => expect(useProjects.getState().selectedId).toBe('a'))
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('fresh'))
  })

  it('two quick openSession calls to two other projects open the second chat', async () => {
    withProjects()
    await mount()
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('old'))
    const db = deferred<unknown>(); const dc = deferred<unknown>()
    apiAnswers.getSessions = (pid) => (pid === 'b' ? db.promise : pid === 'c' ? dc.promise : server.a)
    apiAnswers.createSession = (pid) => {
      const n = sess(pid === 'b' ? 'sb' : 'sc', pid as string)
      server[pid as string].push(n)
      return n
    }
    await pickRow('Beta')
    await waitFor(() => expect(useProjects.getState().selectedId).toBe('b'))
    await pickRow('Gamma')
    await waitFor(() => expect(useProjects.getState().selectedId).toBe('c'))
    await act(async () => { db.resolve([...server.b]) })
    await flush()
    await act(async () => { dc.resolve([...server.c]) })
    await flush()
    expect(useSessions.getState().selectedId).toBe('sc')
    expect(useSessions.getState().sessions.map((x) => x.id)).toEqual(['c-old', 'sc'])
  })

  it('same-project openSession is dropped if the project changed during its load', async () => {
    withProjects()
    await mount()
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('old'))
    const da = deferred<unknown>()
    apiAnswers.getSessions = (pid) => (pid === 'a' ? da.promise : server[pid as string])
    await pickRow('Alpha')
    await waitFor(() => expect(apiCalls.some((c) => c[0] === 'createSession')).toBe(true))
    await flush()
    act(() => useProjects.getState().select('b'))
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('b-old'))
    await act(async () => { da.resolve([...server.a]) })
    await flush()
    expect(useSessions.getState().selectedId).toBe('b-old')
    expect(useSessions.getState().sessions.map((x) => x.id)).toEqual(['b-old'])
  })

  it('opening a chat of another project from the sidebar shows that chat, not the project\'s first one', async () => {
    withProjects()
    server.c.push(sess('c-second', 'c'))
    apiAnswers.getOpenChats = () => [{ ...sess('c-second', 'c'), project_name: 'Gamma', project_hidden: 0 }]
    await mount()
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('old'))
    const row = (await screen.findByText('c-second')).closest('[data-session-row]') as HTMLElement
    fireEvent.click(row)
    await waitFor(() => expect(useProjects.getState().selectedId).toBe('c'))
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('c-second'))
    await flush()
    expect(useSessions.getState().selectedId).toBe('c-second')
  })

  it('Add project opens the new project’s page, not a blank chat view', async () => {
    await mount()
    apiCalls.length = 0
    act(() => useNewChat.getState().open('new-project-only'))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Zed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(useProjects.getState().selectedId).toBe('z'))
    expect(await screen.findByText(/one repository each/i)).toBeInTheDocument()
    expect(apiCalls.some((c) => c[0] === 'createSession')).toBe(false)
  })

  it('a reload on a No-project chat’s link opens that chat', async () => {
    useProjects.setState({ load: realProjectsLoad, projects: [], selectedId: null } as never)
    apiAnswers.getProjects = () => [{ id: 'a', name: 'Alpha', role: '' }]
    server['no-project'] = [sess('np-old', 'no-project'), sess('np1', 'no-project')]
    window.history.replaceState(null, '', '/?project=no-project&session=np1')
    await mount()
    await flush()
    expect(useProjects.getState().selectedId).toBe('no-project')
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('np1'))
  })

  it('a link to a project that no longer exists still falls back to the first one', async () => {
    useProjects.setState({ load: realProjectsLoad, projects: [], selectedId: null } as never)
    apiAnswers.getProjects = () => [{ id: 'a', name: 'Alpha', role: '' }]
    window.history.replaceState(null, '', '/?project=gone&session=x')
    await mount()
    await flush()
    await waitFor(() => expect(useProjects.getState().selectedId).toBe('a'))
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('old'))
  })

  it('the open list is read again when the connection comes back after a gap', async () => {
    useOpenChats.setState({ load: realOpenChatsLoad, chats: [], loaded: false })
    let listed = [{ ...sess('old', 'a'), project_name: 'Alpha', project_hidden: 0 }]
    apiAnswers.getOpenChats = () => listed
    await mount()
    act(() => wsMock.status?.(true))          // the first connect is no gap
    await flush()
    const reads = () => apiCalls.filter((c) => c[0] === 'getOpenChats').length
    const before = reads()
    listed = [...listed, { ...sess('missed', 'a'), project_name: 'Alpha', project_hidden: 0 }]
    act(() => wsMock.status?.(false))
    act(() => wsMock.status?.(true))
    await flush()
    expect(reads()).toBe(before + 1)
    expect(useOpenChats.getState().chats.map((c) => c.id)).toContain('missed')
  })

  it('a rejected same-project load still opens the chat', async () => {
    await mount()
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('old'))
    apiAnswers.getSessions = () => Promise.reject(new Error('offline'))
    await pickRow('Alpha')
    await waitFor(() => expect(useSessions.getState().selectedId).toBe('fresh'))
  })
})

describe('first-run onboarding', () => {
  beforeEach(() => {
    quiet(useAuth, 'checkStatus')
    quiet(useProjects, 'load')
    quiet(useSettings, 'load')
    quiet(useGlobalStats, 'load')
    quiet(useQueue, 'load')
    quiet(useLlmQueue, 'load')
    quiet(useInbox, 'load')
    quiet(useProcesses, 'load')
    quiet(useOverview, 'load')
    quiet(useModelStatus, 'refresh')
    quiet(useKnowledge, 'load')
    quiet(useSessions, 'load')
    quiet(useOpenChats, 'load')
    apiAnswers.detectProviders = () => ({
      providers: [
        { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434/v1', reachable: true, models: ['qwen2.5-coder:14b'] },
      ],
    })
  })

  it('shows SetupCard on a fresh install even when the auto-created Default project exists', async () => {
    useProjects.setState({ projects: [{ id: 'default', name: 'Default', role: '' }], selectedId: 'default' })
    useSessions.setState({ sessions: [], selectedId: null })
    useModelStatus.setState({ status: { ready: false, reason: 'unreachable', base_url: 'http://localhost:11434/v1', model: 'qwen2.5-coder:14b' } })

    await mount()
    expect(await screen.findByText(/Choose a model to get started/i)).toBeTruthy()
    expect(screen.getByText('qwen2.5-coder:14b')).toBeTruthy()
  })
})
