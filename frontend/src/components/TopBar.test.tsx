// @vitest-environment jsdom
// The top bar (spec §1.4): the wordmark, where you are, one pill per model server, and ⌘K. What a
// pill claims is only what the app knows — a pulse means reachable, and only the primary has a
// reachability signal; each pill's slot meter counts the model calls running on that server now,
// against its parallel.
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { TopBar } from './TopBar'
import { CommandPalette } from './CommandPalette'
import { useSettings } from '../store/settings'
import { useModelStatus } from '../store/modelStatus'
import { useProjects } from '../store/projects'
import { useSessions } from '../store/sessions'
import { useSessionState } from '../store/sessionState'
import { useLlmQueue } from '../store/llmQueue'
import type { LlmSettings } from '../lib/api'
import { useRail } from '../store/rail'
import { useApprovals } from '../store/approvals'
vi.mock('../lib/api')

const SID = 's1'
const SERVERS = [
  { id: 'primary', name: 'server-a', base_url: '', api_key: '', parallel: 4 },
  { id: 'b', name: 'server-b', base_url: 'http://server-b:1234/v1', api_key: '', parallel: 2 },
]

function settings(over: Partial<LlmSettings> = {}) {
  useSettings.setState({
    settings: {
      ...useSettings.getState().settings,
      base_url: 'http://server-a:8000/v1', model: 'model-main', api_key: '',
      model_servers: SERVERS, execution_model: '', verification_model: 'b::model-verify',
      ...over,
    } as LlmSettings,
  })
}

const pill = (name: string) => screen.getByTestId(`server-pill-${name}`)
const calls = (list: [string, 'running' | 'queued' | 'waiting_media'][]) =>
  useLlmQueue.setState({ calls: list.map(([server, state], i) => ({ id: `c${i}`, model: 'm', state,
                                                                    since: 0, elapsed_ms: 0, server })) })

beforeEach(() => {
  useSessionState.setState({ slices: {} })
  useLlmQueue.setState({ calls: [], speed: {} })
  useModelStatus.setState({ status: { ready: true, reason: 'ok', base_url: '', model: 'model-main' } })
  useProjects.setState({ projects: [{ id: 'p1', name: 'acme', role: '' } as any], selectedId: 'p1' })
  useSessions.setState({ sessions: [{ id: SID, title: 'first-session' } as any], selectedId: SID })
  settings()
})
afterEach(() => cleanup())

describe('the top bar', () => {
  it('is 44px, with the pixel wordmark and GLYPH', () => {
    render(<TopBar sessionId={SID} connected />)
    const bar = screen.getByRole('banner')
    expect(bar.className).toMatch(/\bh-11\b/)
    expect(within(bar).getByText('GLYPH')).toBeTruthy()
    expect(bar.querySelectorAll('svg rect')).toHaveLength(5)
  })

  it('says where you are: project / session', () => {
    render(<TopBar sessionId={SID} connected />)
    const crumbs = screen.getByRole('navigation', { name: /where you are/i })
    expect(crumbs.textContent).toContain('acme')
    expect(crumbs.textContent).toContain('first-session')
  })

  it('leaves the session out when none is open', () => {
    render(<TopBar sessionId={null} connected />)
    const crumbs = screen.getByRole('navigation', { name: /where you are/i })
    expect(crumbs.textContent).toContain('acme')
    expect(crumbs.textContent).not.toContain('first-session')
  })

  it('shows one pill per model server, each with the model a role runs on it', () => {
    render(<TopBar sessionId={SID} connected />)
    expect(screen.getAllByTestId(/^server-pill-/)).toHaveLength(2)
    expect(pill('server-a').textContent).toContain('model-main')
    expect(pill('server-b').textContent).toContain('model-verify')
    expect(pill('server-b').textContent).toContain('verify')
  })

  it('shows the primary alone before any servers are configured', () => {
    settings({ model_servers: undefined })
    render(<TopBar sessionId={SID} connected />)
    expect(screen.getAllByTestId(/^server-pill-/)).toHaveLength(1)
    expect(pill('Primary').textContent).toContain('model-main')
  })

  it('pulses the primary while it is reachable, and never guesses for the others', () => {
    render(<TopBar sessionId={SID} connected />)
    const dot = within(pill('server-a')).getByTestId('server-dot')
    expect(dot.className).toMatch(/\bg-pulse\b/)
    expect(dot.getAttribute('data-state')).toBe('reachable')
    expect(within(pill('server-b')).queryByTestId('server-dot')).toBeNull()
  })

  it('does not pulse a primary that is not ready', () => {
    useModelStatus.setState({ status: { ready: false, reason: 'unreachable', base_url: '', model: '' } })
    render(<TopBar sessionId={SID} connected />)
    const dot = within(pill('server-a')).getByTestId('server-dot')
    expect(dot.className).not.toMatch(/\bg-pulse\b/)
    expect(dot.getAttribute('data-state')).toBe('unreachable')
  })

  it('claims nothing about the primary while the backend itself is gone', () => {
    render(<TopBar sessionId={SID} connected={false} />)
    expect(within(pill('server-a')).queryByTestId('server-dot')).toBeNull()
  })

  it('meters the model calls running on each server against its parallel', () => {
    calls([['primary', 'running'], ['primary', 'running'], ['b', 'running']])
    render(<TopBar sessionId={SID} connected />)
    const meter = within(pill('server-a')).getByTestId('slot-meter')
    expect(meter.textContent).toContain('2/4')
    const cells = within(meter).getAllByTestId('slot-cell')
    expect(cells).toHaveLength(4)
    expect(cells.filter((c) => c.getAttribute('data-on') === 'true')).toHaveLength(2)
    // every server has a live count now — the verifier's too (26/9: it only ever showed "2 slots")
    expect(within(pill('server-b')).getByTestId('slot-meter').textContent).toContain('1/2')
  })

  it('reads 1/4 while the model works, with no sub-agent anywhere (26/9: it read 0/4)', () => {
    calls([['primary', 'running']])
    render(<TopBar sessionId={SID} connected />)
    expect(within(pill('server-a')).getByTestId('slot-meter').textContent).toContain('1/4')
  })

  it('says how many calls wait for a slot', () => {
    calls([['b', 'running'], ['b', 'running'], ['b', 'queued']])
    render(<TopBar sessionId={SID} connected />)
    expect(within(pill('server-b')).getByTestId('slot-meter').textContent).toContain('2/2+1 waiting')
    expect(pill('server-b').getAttribute('title')).toContain('2 of 2 parallel slots in use now, 1 call waiting')
  })

  it('names a call held back for a video apart from one waiting for a slot', () => {
    // A call Glyph holds while a video renders is not queued for a slot: a free slot does not
    // help it, and "waiting" alone sent people looking at the parallel setting.
    calls([['b', 'running'], ['b', 'queued'], ['b', 'waiting_media'], ['b', 'waiting_media']])
    render(<TopBar sessionId={SID} connected />)
    const meter = within(pill('server-b')).getByTestId('slot-meter').textContent ?? ''
    expect(meter).toContain('1/2+1 waiting')
    expect(meter).toContain('+2 waiting for a render')
    const title = pill('server-b').getAttribute('title') ?? ''
    expect(title).toContain('1 of 2 parallel slots in use now, 1 call waiting for one')
    expect(title).toContain('2 calls waiting for a render')
  })

  it('reads 0 on every server when nothing is running', () => {
    render(<TopBar sessionId={SID} connected />)
    expect(within(pill('server-a')).getByTestId('slot-meter').textContent).toContain('0/4')
    expect(within(pill('server-b')).getByTestId('slot-meter').textContent).toContain('0/2')
  })

  it('shows a server\'s measured writing speed next to its slots, with the detail on hover', () => {
    const now = Date.now()
    useLlmQueue.setState({ speed: { b: { tok_s: 38.4, ttft_ms: 4200, model: 'GLM-5.3-Flash', samples: 5,
                                         at: now / 1000 - 125 } } })
    render(<TopBar sessionId={SID} connected />)
    const rate = within(pill('server-b')).getByTestId('server-speed')
    expect(rate.textContent).toContain('38 tok/s')
    const title = rate.getAttribute('title') ?? ''
    // what was measured, honestly: measured calls only, and a first token (which also waits on a
    // model load or hidden reasoning — so not "reading the prompt"), and how old the number is
    expect(title).toBe('Writing speed 38 tok/s (last 5 measured calls) · first token after 4.2 s on '
                       + 'average · GLM-5.3-Flash · updated 2 min ago')
    expect(pill('server-b').getAttribute('title')).toContain('Writing speed 38 tok/s')
  })

  it('shows no speed on a server where nothing has been measured yet', () => {
    useLlmQueue.setState({ speed: { b: { tok_s: 20, ttft_ms: 300, model: 'm', samples: 1, at: Date.now() / 1000 - 5 } } })
    render(<TopBar sessionId={SID} connected />)
    expect(within(pill('server-a')).queryByTestId('server-speed')).toBeNull()
    expect(pill('server-a').textContent).not.toContain('tok/s')
    expect(pill('server-a').getAttribute('title')).not.toContain('Writing speed')
    // one call is one call, said as such; a sub-second first token is said in ms
    const title = within(pill('server-b')).getByTestId('server-speed').getAttribute('title') ?? ''
    expect(title).toBe('Writing speed 20 tok/s (last measured call) · first token after 300 ms · m · updated 5 s ago')
  })

  it('says how old an hours-old speed is', () => {
    useLlmQueue.setState({ speed: { b: { tok_s: 20, ttft_ms: null, model: null, samples: 2, at: Date.now() / 1000 - 3 * 3600 - 10 } } })
    render(<TopBar sessionId={SID} connected />)
    expect(within(pill('server-b')).getByTestId('server-speed').getAttribute('title'))
      .toBe('Writing speed 20 tok/s (last 2 measured calls) · updated 3 h ago')
  })

  it('with several streams at once, shows the server\'s total and says the per-stream speed on hover', () => {
    // 9/10: four sub-agents at ~17 tok/s each read as a "15 tok/s" server
    useLlmQueue.setState({ speed: { b: { tok_s: 17, ttft_ms: 5500, model: 'GLM', samples: 3,
                                         at: Date.now() / 1000 - 5, streams: 4, total_tok_s: 68 } } })
    render(<TopBar sessionId={SID} connected />)
    const rate = within(pill('server-b')).getByTestId('server-speed')
    expect(rate.textContent).toContain('68 tok/s')
    expect(rate.getAttribute('title')).toBe('Writing speed 68 tok/s in total over the last minute · '
      + '17 tok/s per stream with 4 at once (last 3 measured calls) · first token after 5.5 s on '
      + 'average · GLM · updated 5 s ago')
  })

  it('with several streams and nothing written in the last minute, says the figure is per stream', () => {
    useLlmQueue.setState({ speed: { b: { tok_s: 17, ttft_ms: null, model: null, samples: 3, at: null,
                                         streams: 4, total_tok_s: null } } })
    render(<TopBar sessionId={SID} connected />)
    expect(within(pill('server-b')).getByTestId('server-speed').textContent).toContain('17 tok/s per stream')
  })

  it('shows live combined tok/s across active streams immediately, even before the first call finishes', () => {
    useLlmQueue.setState({ speed: { b: { tok_s: 20, ttft_ms: null, model: 'Qwen4-35B-A3B', samples: 0,
                                         at: Date.now() / 1000, streams: 4, total_tok_s: 80, live: true } } })
    render(<TopBar sessionId={SID} connected />)
    const rate = within(pill('server-b')).getByTestId('server-speed')
    expect(rate.textContent).toContain('80 tok/s')
    expect(rate.getAttribute('title')).toBe(
      'Writing speed 80 tok/s in total now · 20 tok/s per stream across 4 active streams · Qwen4-35B-A3B',
    )
  })

  it('keeps one decimal for a slow model', () => {
    useLlmQueue.setState({ speed: { primary: { tok_s: 4.6, ttft_ms: 12000, model: 'm', samples: 2, at: null } } })
    render(<TopBar sessionId={SID} connected />)
    expect(within(pill('server-a')).getByTestId('server-speed').textContent).toContain('4.6 tok/s')
  })

  it('says the dot\'s state in words for a screen reader, not only in colour', () => {
    render(<TopBar sessionId={SID} connected />)
    const label = within(pill('server-a')).getByText(/^reachable$/i)
    expect(label.className).toMatch(/\bsr-only\b/)
    cleanup()
    useModelStatus.setState({ status: { ready: false, reason: 'unreachable', base_url: '', model: '' } })
    render(<TopBar sessionId={SID} connected />)
    expect(within(pill('server-a')).getByText(/^not reachable$/i).className).toMatch(/\bsr-only\b/)
  })

  it('labels the palette chord for the platform it runs on', () => {
    const platform = vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Win32')
    render(<TopBar sessionId={SID} connected />)
    expect(screen.getByRole('button', { name: /command palette/i }).textContent).toBe('Ctrl K')
    cleanup()
    platform.mockReturnValue('MacIntel')
    render(<TopBar sessionId={SID} connected />)
    expect(screen.getByRole('button', { name: /command palette/i }).textContent).toBe('⌘K')
    platform.mockRestore()
  })

  it('opens the command palette from the ⌘K button', () => {
    render(<><TopBar sessionId={SID} connected /><CommandPalette onRun={() => {}} /></>)
    expect(screen.queryByRole('dialog', { name: /command palette/i })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /command palette/i }))
    expect(screen.getByRole('dialog', { name: /command palette/i })).toBeTruthy()
  })

  it('shows the Quit button on localhost when connected and onQuit is given', () => {
    const onQuit = vi.fn()
    render(<TopBar sessionId={SID} connected onQuit={onQuit} />)
    const btn = screen.getByRole('button', { name: /quit glyph/i })
    fireEvent.click(btn)
    expect(onQuit).toHaveBeenCalledTimes(1)
  })

  it('hides the Quit button when disconnected or without onQuit', () => {
    const { rerender } = render(<TopBar sessionId={SID} connected />)
    expect(screen.queryByRole('button', { name: /quit glyph/i })).toBeNull()
    rerender(<TopBar sessionId={SID} connected={false} onQuit={() => {}} />)
    expect(screen.queryByRole('button', { name: /quit glyph/i })).toBeNull()
  })
})

// The activity rail is hidden until asked for (redesign A2 Task 0); its toggle lives here.
describe('the top bar\'s activity toggle', () => {
  beforeEach(() => {
    useRail.setState({ open: false, seen: [] })
    useApprovals.setState({ pending: [] })
  })

  it('is an icon-only button named Activity that says whether the rail is open', () => {
    render(<TopBar sessionId={SID} connected />)
    const toggle = within(screen.getByRole('banner')).getByRole('button', { name: 'Activity' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(useRail.getState().open).toBe(true)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
  })

  it('carries the count of what waits in the rail', () => {
    useApprovals.setState({ pending: [{ id: 'a1', command: 'make' }] })
    render(<TopBar sessionId={SID} connected />)
    expect(within(screen.getByRole('banner')).getByTestId('rail-needs-you').textContent).toContain('1')
  })
})
