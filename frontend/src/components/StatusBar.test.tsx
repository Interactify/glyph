// @vitest-environment jsdom
// The context meter says how full the window is; its bill says what the turn is paying for. The
// rows are an uncalibrated chars/4 estimate while the meter is calibrated (or the server's own
// count), so they are shown as SHARES of the bill's own total — never as parts that add up to the
// meter's number.
import { Profiler } from 'react'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { StatusBar } from './StatusBar'
import { useSessionState } from '../store/sessionState'
import { useSettings } from '../store/settings'
import { api, type BehaviourEntry, type PluginEntry } from '../lib/api'

const SID = 's1'
const BILL = [
  { name: 'persona', tokens: 600 },
  { name: 'no_workdir', tokens: 90 },
  { name: 'tools:files', tokens: 330 },
  { name: 'tools:shell', tokens: 340 },
  { name: 'tools:find_tool', tokens: 240 },
  { name: 'history', tokens: 400 },
]   // total 2,000

const feed = (ev: any) => useSessionState.getState().handleEvent({ ...ev, session_id: SID })

beforeEach(() => useSessionState.setState({ slices: {} }))
afterEach(() => { cleanup(); vi.restoreAllMocks() })

const openBill = () => {
  fireEvent.click(screen.getByRole('button', { name: /what this prompt is made of/i }))
  return screen.getByRole('dialog', { name: /what this prompt is made of/i })
}
const rowNames = (pop: HTMLElement) =>
  within(pop).getAllByTestId('bill-row').map((r) => r.getAttribute('data-name'))

describe('the context meter bill', () => {
  it('keeps the latest bill on the session, replaced by every context_usage', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    expect(useSessionState.getState().get(SID).bill).toEqual(BILL)
    feed({ type: 'context_usage', used: 10, limit: 32000 })    // a window no run itemised
    expect(useSessionState.getState().get(SID).bill).toEqual([])
  })

  it('shows the rows largest first, with the tools collapsed into one row', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    // tools = 330 + 340 + 240 = 910
    expect(rowNames(pop)).toEqual(['tools', 'persona', 'history', 'no_workdir'])
    expect(within(pop).getByText('tools (3)')).toBeTruthy()
    expect(within(pop).queryByText('shell')).toBeNull()
  })

  // Final review M13: the bill takes focus when it opens, so it gives it back to the meter on Escape.
  it('gives the keyboard back to the meter when it closes', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    expect(document.activeElement).toBe(pop)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /what this prompt is made of/i }))
  })

  it('shows each row as a share of the bill with its token count', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    const persona = within(pop).getAllByTestId('bill-row').find((r) => r.getAttribute('data-name') === 'persona')!
    expect(persona.textContent).toContain('30%')       // 600 / 2,000
    expect(persona.textContent).toContain('600')
  })

  it('labels the total as an estimate, not as the meter number', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    expect(within(pop).getByText(/≈ 2,000 tokens \(estimate\)/)).toBeTruthy()
    expect(within(pop).queryByText(/2,500/)).toBeNull()
  })

  it('expands the tools row into one row per tool, largest first', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    fireEvent.click(within(pop).getByRole('button', { name: /tools \(3\)/ }))
    const tools = within(pop).getAllByTestId('bill-tool').map((r) => r.getAttribute('data-name'))
    expect(tools).toEqual(['shell', 'files', 'find_tool'])
  })

  // Like the git popover beside it: a person who opened it from the keyboard lands IN it, rather
  // than having to Tab across the whole screen to reach what they just asked for.
  it('takes focus when it opens, and opens with the overlay entrance', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    expect(document.activeElement).toBe(pop)
    expect(pop.getAttribute('tabindex')).toBe('-1')
    expect(pop.className).toContain('g-glitch-in')
    expect(pop.className).not.toMatch(/shadow/)
  })

  it('offers no bill where no run itemised the prompt', () => {
    feed({ type: 'context_usage', used: 10, limit: 32000 })
    render(<StatusBar sessionId={SID} />)
    expect(screen.queryByRole('button', { name: /what this prompt is made of/i })).toBeNull()
    expect(screen.getByText('10 / 32,000')).toBeTruthy()          // the meter itself is unchanged
  })
})

const entry = (name: string, over: Partial<BehaviourEntry> = {}): BehaviourEntry => ({
  name, purpose: `${name} purpose`, hook: 'before_turn', bundles: ['large', 'small'],
  avoid_when: '', required: false, dynamic: false, cost: 50, active: true, ...over })

describe('the bill says which behaviours spoke', () => {
  it('keeps this run\'s spoken behaviours as name × count and tokens', () => {
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'run_started', task: 'x' })
    feed({ type: 'behaviour_spoke', name: 'read_loop', tokens: 60 })
    feed({ type: 'behaviour_spoke', name: 'no_progress', tokens: 45 })
    feed({ type: 'behaviour_spoke', name: 'read_loop', tokens: 60 })
    feed({ type: 'behaviour_spoke', name: 'cut_off', tokens: 30, delegation_id: 'd1' })  // a sub-agent's run is this run's too
    feed({ type: 'run_started', task: 'sub', delegation_id: 'd2' })                      // a sub-agent starting is not a new run
    expect(useSessionState.getState().get(SID).spoken).toEqual([
      { name: 'read_loop', count: 2, tokens: 120 },
      { name: 'no_progress', count: 1, tokens: 45 },
      { name: 'cut_off', count: 1, tokens: 30 },
    ])
  })

  it('starts clean when the session starts working, and only the tally does', () => {
    // A plan run: its behaviours were said before the executor's own top-level run_started (the
    // plan leaf retry is said between runs), so a reset on run_started would lose them.
    feed({ type: 'session_status', status: 'done' })
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    feed({ type: 'behaviour_spoke', name: 'read_loop', tokens: 60 })   // the previous run's
    feed({ type: 'session_status', status: 'queued' })
    feed({ type: 'session_status', status: 'running' })
    expect(useSessionState.getState().get(SID).spoken).toEqual([])
    expect(useSessionState.getState().get(SID).bill).toEqual(BILL)       // nothing else is touched
    feed({ type: 'behaviour_spoke', name: 'leaf_retry_feedback', tokens: 20 })
    feed({ type: 'run_started', task: 'run the plan' })
    expect(useSessionState.getState().get(SID).spoken).toEqual([
      { name: 'leaf_retry_feedback', count: 1, tokens: 20 }])
  })

  it('keeps the person\'s run when the engine follows it with a nudge run', () => {
    // the main run, then the engine's follow-up run (a tagged nudge as its task) — one piece of
    // work for the person. The engine says `running` once per queue item, before the main run
    // (engine.py), so no status comes between the two runs. A `running` AFTER a top-level
    // run_finished is the next item's — new work, which starts its own tally (sessionStateMeter).
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'run_started', task: 'build it' })
    feed({ type: 'behaviour_spoke', name: 'cut_off', tokens: 30 })
    feed({ type: 'run_finished' })
    feed({ type: 'behaviour_spoke', name: 'plan_missing', tokens: 40 })
    feed({ type: 'run_started', task: '[Glyph · plan_missing]\n…' })
    expect(useSessionState.getState().get(SID).spoken.map((b) => b.name))
      .toEqual(['cut_off', 'plan_missing'])
  })

  it('keeps the tally when a plan resumes from a phase stop', () => {
    // A project-build plan pauses at a phase stop and resumes: the same run carrying on.
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'behaviour_spoke', name: 'read_loop', tokens: 60 })
    feed({ type: 'session_status', status: 'paused' })
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'behaviour_spoke', name: 'no_progress', tokens: 45 })
    expect(useSessionState.getState().get(SID).spoken.map((b) => b.name))
      .toEqual(['read_loop', 'no_progress'])
  })

  it('renders the spoken behaviours in the popover', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    feed({ type: 'behaviour_spoke', name: 'read_loop', tokens: 60 })
    feed({ type: 'behaviour_spoke', name: 'read_loop', tokens: 60 })
    feed({ type: 'behaviour_spoke', name: 'quiet_stretch', tokens: 0 })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    const rows = within(pop).getAllByTestId('spoken-row')
    expect(rows.map((r) => r.getAttribute('data-name'))).toEqual(['read_loop', 'quiet_stretch'])
    expect(rows[0].textContent).toContain('×2')
    expect(rows[0].textContent).toContain('120')
  })

  it('says so when no behaviour spoke', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    expect(within(pop).getByText(/none spoke this run/i)).toBeTruthy()
  })

  const CATALOGUE = {
    bundle: 'large',
    rows: [
      entry('read_loop', { cost: 60, avoid_when: 'read_loop avoid.' }),
      entry('repeat_skip', { cost: 40, active: false, bundles: ['small'] }),
      entry('verify_rejected', { cost: 20, dynamic: true, required: true }),
    ],
  }

  it('lists the whole catalogue collapsed beneath, priced, for the bundle the server uses', async () => {
    // the browser's own copy of the settings says small; the server's runs are on large
    useSettings.setState((s) => ({ settings: { ...s.settings, large_model_mode: false } }))
    const spy = vi.spyOn(api, 'behaviours').mockResolvedValue(CATALOGUE)
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    expect(within(pop).queryAllByTestId('catalogue-row')).toEqual([])      // collapsed
    expect(spy).not.toHaveBeenCalled()                                     // read only when opened
    fireEvent.click(within(pop).getByRole('button', { name: /every behaviour/i }))
    expect(spy).toHaveBeenCalledWith()                                     // the server says which
    const rows = await within(pop).findAllByTestId('catalogue-row')
    expect(rows.map((r) => r.getAttribute('data-name'))).toEqual(['read_loop', 'repeat_skip', 'verify_rejected'])
    expect(rows[1].getAttribute('data-active')).toBe('false')
    expect(rows[0].getAttribute('data-active')).toBe('true')
    expect(rows[2].textContent).toContain('from 20')                        // a dynamic one's floor
    expect(rows[0].textContent).toContain('60')
    expect(rows[0].textContent).not.toContain('from')
    expect(within(pop).getByText(/large bundle/i)).toBeTruthy()
    expect(within(pop).getByText(/adds at least/i)).toBeTruthy()            // what "from N" means
  })

  it('reaches every behaviour\'s purpose without a mouse, and says which the bundle leaves out', async () => {
    vi.spyOn(api, 'behaviours').mockResolvedValue(CATALOGUE)
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    const toggle = within(pop).getByRole('button', { name: /every behaviour/i })
    fireEvent.click(toggle)
    const rows = await within(pop).findAllByTestId('catalogue-row')
    const list = document.getElementById(toggle.getAttribute('aria-controls') || '')
    expect(list).toBeTruthy()                                              // the toggle names what it opens
    expect(list!.contains(rows[0])).toBe(true)
    // a row is a button that opens its purpose and when not to have it
    const row = within(rows[0]).getByRole('button', { name: /read_loop/ })
    expect(row.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(row)
    expect(row.getAttribute('aria-expanded')).toBe('true')
    expect(within(rows[0]).getByText('read_loop purpose')).toBeTruthy()
    expect(within(rows[0]).getByText(/read_loop avoid\./)).toBeTruthy()
    // struck through is not the only way it is said
    expect(within(rows[1]).getByText(/not in this bundle/i)).toBeTruthy()
    expect(within(rows[0]).queryByText(/not in this bundle/i)).toBeNull()
  })
})

const pluginEntry = (name: string, over: Partial<PluginEntry> = {}): PluginEntry => ({
  name, purpose: `${name} purpose`, avoid_when: `${name} avoid.`, active: true, reason: '',
  tools: [name], on_request_tools: [], price: 50, price_when_fetched: 0, ...over })

describe('the bill shows every plugin\'s price', () => {
  const PLUGINS = {
    plugins: [
      pluginEntry('code', { price: 80 }),
      pluginEntry('browser', { tools: [], on_request_tools: ['browser'], price: 0, price_when_fetched: 400 }),
      pluginEntry('godot', { active: false, reason: 'no Godot project detected', tools: [], price: 0 }),
    ],
  }

  it('reads this session\'s plugins only once the bill is opened', async () => {
    const spy = vi.spyOn(api, 'plugins').mockResolvedValue(PLUGINS)
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    expect(spy).not.toHaveBeenCalled()
    const pop = openBill()
    expect(spy).toHaveBeenCalledWith(SID)
    const rows = await within(pop).findAllByTestId('plugin-row')
    expect(rows.map((r) => r.getAttribute('data-name'))).toEqual(['code', 'browser', 'godot'])
  })

  it('puts active plugins first, priced, and dims inactive ones with why not', async () => {
    vi.spyOn(api, 'plugins').mockResolvedValue(PLUGINS)
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    const rows = await within(pop).findAllByTestId('plugin-row')
    expect(rows[0].getAttribute('data-name')).toBe('code')
    expect(rows[0].getAttribute('data-active')).toBe('true')
    expect(rows[0].textContent).toContain('≈80 tokens per turn')
    const godot = rows.find((r) => r.getAttribute('data-name') === 'godot')!
    expect(godot.getAttribute('data-active')).toBe('false')
    // the reason is plain visible text, not a hover-only title — reachable without a mouse
    expect(godot.querySelector('[title]')).toBeNull()
    expect(godot.textContent).toContain('no Godot project detected')
  })

  it('prices an on-request plugin by what fetching it costs, not a misleading 0', async () => {
    vi.spyOn(api, 'plugins').mockResolvedValue(PLUGINS)
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    const rows = await within(pop).findAllByTestId('plugin-row')
    const browser = rows.find((r) => r.getAttribute('data-name') === 'browser')!
    expect(browser.getAttribute('data-active')).toBe('true')
    expect(browser.textContent).toContain('on request ~400')
    expect(browser.textContent).not.toContain('tokens per turn')   // its price is 0 — nothing to say
  })

  it('shows BOTH numbers for a plugin with a per-turn price and an on-request tool', async () => {
    const both = pluginEntry('godot', {
      price: 120, tools: ['godot'], on_request_tools: ['fennara_extra'], price_when_fetched: 90,
    })
    vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: [both] })
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    const row = (await within(pop).findAllByTestId('plugin-row'))[0]
    expect(row.textContent).toContain('≈120 tokens per turn')
    expect(row.textContent).toContain('on request ~90')
  })

  it('says so when the plugins could not be read', async () => {
    vi.spyOn(api, 'plugins').mockRejectedValue(new Error('boom'))
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    expect(await within(pop).findByText(/plugins could not be read/i)).toBeTruthy()
  })
})

// The 26px status bar (spec §1.4): run state + elapsed, the context bill as `used / window` and an
// 8-cell meter, the search provider, the theme.
describe('the status bar line', () => {
  afterEach(() => {
    vi.useRealTimers()
    document.documentElement.removeAttribute('data-theme')
    useSettings.setState({ settings: { ...useSettings.getState().settings, search_provider: undefined } })
  })

  it('is 26px tall', () => {
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByRole('contentinfo').className).toMatch(/h-\[26px\]/)
  })

  it('says idle when nothing runs', () => {
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByTestId('run-state').textContent).toMatch(/idle/)
  })

  it('says running and for how long, counted from the step into running', () => {
    vi.useFakeTimers()
    vi.setSystemTime(10_000_000)
    feed({ type: 'session_status', status: 'running' })
    feed({ type: 'run_started', task: 'x' })
    vi.setSystemTime(10_000_000 + 252_000)            // 4 min 12 s later
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByTestId('run-state').textContent).toMatch(/running\s*04:12/)
  })

  it('says running without a clock it does not have (a session reopened mid-run)', () => {
    useSessionState.getState().markRunningIf(SID, true)
    render(<StatusBar sessionId={SID} />)
    const state = screen.getByTestId('run-state').textContent ?? ''
    expect(state).toMatch(/running/)
    expect(state).not.toMatch(/\d\d:\d\d/)
  })

  it('draws the context as 8 cells, lit in proportion', () => {
    feed({ type: 'context_usage', used: 8000, limit: 32000 })     // 25% → 2 of 8
    render(<StatusBar sessionId={SID} />)
    const cells = screen.getAllByTestId('ctx-cell')
    expect(cells).toHaveLength(8)
    expect(cells.filter((c) => c.getAttribute('data-on') === 'true')).toHaveLength(2)
  })

  it('lights at least one cell for any use at all, and all of them when full', () => {
    feed({ type: 'context_usage', used: 10, limit: 32000 })
    const { unmount } = render(<StatusBar sessionId={SID} />)
    expect(screen.getAllByTestId('ctx-cell').filter((c) => c.getAttribute('data-on') === 'true')).toHaveLength(1)
    unmount()
    feed({ type: 'context_usage', used: 40000, limit: 32000 })
    render(<StatusBar sessionId={SID} />)
    expect(screen.getAllByTestId('ctx-cell').filter((c) => c.getAttribute('data-on') === 'true')).toHaveLength(8)
  })

  it('names the search provider asked first', () => {
    useSettings.setState({ settings: { ...useSettings.getState().settings, search_provider: 'searxng' } })
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByTestId('search-provider').textContent).toMatch(/searxng/)
  })

  it('names the theme on screen, following <html data-theme>', async () => {
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByTestId('theme-name').textContent).toBe('tokyo night')
    document.documentElement.setAttribute('data-theme', 'nord')
    expect(await screen.findByText('nord')).toBeTruthy()
  })
})

// The bill opens UPWARD out of a 26px bar (absolute bottom-full). Any element between it and the
// footer that clips overflow — overflow-x-auto forces overflow-y to auto as well, `truncate` is
// overflow:hidden — cuts the dialog off at the bar's top edge, behaviours and plugins with it.
// jsdom computes no layout, so this is a structural assertion on the class lists.
describe('the bill is never clipped by the bar', () => {
  const CLIPS = /(?:^|:)(?:overflow(?:-[xy])?-(?!visible$)[a-z]+|truncate|text-ellipsis|contain-[a-z]+)$/

  it('nothing from the dialog up to the footer clips overflow', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    const pop = openBill()
    const footer = screen.getByRole('contentinfo')
    const chain: Array<{ tag: string; clips: string[] }> = []
    for (let el: HTMLElement | null = pop.parentElement; el; el = el.parentElement) {
      chain.push({ tag: el.tagName, clips: el.className.split(/\s+/).filter((c) => CLIPS.test(c)) })
      if (el === footer) break
    }
    expect(chain[chain.length - 1].tag).toBe('FOOTER')
    for (const link of chain) expect(link).toEqual({ tag: link.tag, clips: [] })
  })
})

// The git strip is gone (redesign A2 Task 0); what it held is ONE item in this bar whose popover
// opens upward exactly like the bill — so it is held to the bill's rule: nothing between the popover
// and the footer may clip it.
describe('the source-control item lives in the bar, unclipped', () => {
  const CLIPS = /(?:^|:)(?:overflow(?:-[xy])?-(?!visible$)[a-z]+|truncate|text-ellipsis|contain-[a-z]+)$/
  const waitingRepo = {
    part: '', root: '/repo', branch: 'master', detached: false, upstream: 'origin/master', ahead: 0,
    remote: 'origin', unpublished: 0, commits: [], message: 'chore: update',
    files: [{ code: 'M', path: 'src/App.tsx' }, { code: '??', path: 'notes.md' }],
  }

  it('shows the item only when a repository has something waiting', async () => {
    vi.spyOn(api, 'sourceControl').mockResolvedValue({ ok: true, repos: [{ ...waitingRepo, files: [] }] } as never)
    const { unmount } = render(<StatusBar sessionId={SID} projectId="p1" />)
    await act(async () => {})
    expect(screen.queryByRole('button', { name: /^source control/i })).toBeNull()
    unmount()
    vi.spyOn(api, 'sourceControl').mockResolvedValue({ ok: true, repos: [waitingRepo] } as never)
    render(<StatusBar sessionId={SID} projectId="p1" />)
    const item = await screen.findByRole('button', { name: /^source control/i })
    expect(within(screen.getByRole('contentinfo')).getByText('2 changed')).toBe(item.lastElementChild)
  })

  it('nothing from its popover up to the footer clips overflow', async () => {
    vi.spyOn(api, 'sourceControl').mockResolvedValue({ ok: true, repos: [waitingRepo] } as never)
    render(<StatusBar sessionId={SID} projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: /^source control/i }))
    const pop = screen.getByRole('dialog', { name: 'Source control' })
    const footer = screen.getByRole('contentinfo')
    const chain: Array<{ tag: string; clips: string[] }> = []
    for (let el: HTMLElement | null = pop.parentElement; el; el = el.parentElement) {
      chain.push({ tag: el.tagName, clips: el.className.split(/\s+/).filter((c) => CLIPS.test(c)) })
      if (el === footer) break
    }
    expect(chain[chain.length - 1].tag).toBe('FOOTER')
    for (const link of chain) expect(link).toEqual({ tag: link.tag, clips: [] })
  })
})

// The bar reads a handful of the session's fields. Selecting the whole slice re-rendered it on
// every streamed token (the draft is in the slice) — the busiest event there is.
describe('the status bar only re-renders for what it shows', () => {
  it('a streamed assistant_token does not re-render it', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    let renders = 0
    render(
      <Profiler id="status-bar" onRender={() => { renders++ }}>
        <StatusBar sessionId={SID} />
      </Profiler>,
    )
    const before = renders
    act(() => { feed({ type: 'assistant_token', delta: 'hello' }) })
    act(() => { feed({ type: 'assistant_token', delta: ' world' }) })
    expect(useSessionState.getState().get(SID).draft).toBe('hello world')   // the tokens did land
    expect(renders).toBe(before)
  })

  it('still re-renders when what it shows changes', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    act(() => { feed({ type: 'context_usage', used: 16000, limit: 32000, bill: BILL }) })
    expect(screen.getByText('16,000 / 32,000')).toBeTruthy()
  })
})

describe('the context meter says what it shows', () => {
  it('reads resting, the peak and the budget as denominator', () => {
    feed({ type: 'context_usage', used: 42648, limit: 1048576, budget: 300000, window: 1048576,
           peak: 158533, resting: true, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByText('resting 42,648 / 300,000')).toBeTruthy()
    expect(screen.getByText('peak 158,533')).toBeTruthy()
    expect(screen.getByText('14%')).toBeTruthy()
    const cells = screen.getByTestId('ctx-cells')
    expect(cells.getAttribute('title')).toContain('budget 300,000 of a 1,048,576 window')
    expect(cells.getAttribute('title')).toContain('resting: what the next run starts with')
  })

  it('a live reading is not called resting, and a window with no budget reads as before', () => {
    feed({ type: 'context_usage', used: 2500, limit: 32000, bill: BILL })
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByText('2,500 / 32,000')).toBeTruthy()
    expect(screen.queryByText(/^peak /)).toBeNull()
    expect(screen.queryByText(/resting/)).toBeNull()
  })
})
