// @vitest-environment jsdom
/**
 * The collapsed line follows what the sub-agent is doing RIGHT NOW.
 *
 * Two things made it look frozen. It showed how a step ended ("shell · exit 0", 4,312 of 4,560 shell
 * calls), and between steps — where a sub-agent spends most of its time, thinking — it showed the
 * PREVIOUS step, so a model reasoning for three minutes read as a shell command that would not end.
 *
 * Now it has three states, in the order they actually happen: a step running, its thinking after,
 * the next step. A new step or a new stretch of thinking slides in; thinking text updates in place
 * and shimmers, because re-animating on every token is noise, not life.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { useSessionState } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import { api } from '../lib/api'
import { Bubble } from './ConversationPane'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {}, openError: {} } as any)
})

const feed = (ev: any) => useSessionState.getState().handleEvent({ ...ev, session_id: 's1' })
const start = (id: string, command: string) =>
  feed({ type: 'tool_call_start', id, tool: 'shell', args_raw: JSON.stringify({ command }), delegation_id: 'd1' })
const finish = (id: string) =>
  feed({ type: 'tool_call_result', id, tool: 'shell', ok: true, summary: 'exit 0', result: {}, ms: 40, delegation_id: 'd1' })
const think = (text: string) => feed({ type: 'assistant_token', delta: text, delegation_id: 'd1' })

async function collapsed() {
  feed({ type: 'delegation_started', id: 'd1', task: '10 — Menu' })
  // Folded is how a row starts — the working one too — so there is nothing to close first.
  let r!: ReturnType<typeof render>
  await act(async () => {
    r = render(<Bubble {...noop} sessionId="s1"
      m={{ id: '1', role: 'subagent', content: '10 — Menu', refId: 'd1', status: 'running' } as any} />)
  })
  return r
}

const now = (c: HTMLElement) => c.querySelector('[data-now]')

describe('the store keeps what each sub-agent is doing now', () => {
  it('a step that starts is what it is doing', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    start('t1', 'npm run build')
    const n = useSessionState.getState().get('s1').subagentNow?.d1
    expect(n?.kind).toBe('step')
    expect(n?.stepId).toBe('t1')
  })

  it('thinking after a step is what it is doing next', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    start('t1', 'npm run build'); finish('t1')
    think('Bygget er grønt, ')
    think('så jeg går videre til menuen.')
    const n = useSessionState.getState().get('s1').subagentNow?.d1
    expect(n?.kind).toBe('thinking')
    expect(n?.text).toBe('Bygget er grønt, så jeg går videre til menuen.')
  })

  it('the next step replaces the thinking, and does not carry it along', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    think('først tænker den'); start('t2', 'npm test')
    const n = useSessionState.getState().get('s1').subagentNow?.d1
    expect(n?.kind).toBe('step')
    expect(n?.text || '').toBe('')
  })

  it('each change of state is numbered, so the line can animate on it and not on every token', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    start('t1', 'a')
    const s1 = useSessionState.getState().get('s1').subagentNow!.d1.seq
    think('x'); const s2 = useSessionState.getState().get('s1').subagentNow!.d1.seq
    think('y'); const s3 = useSessionState.getState().get('s1').subagentNow!.d1.seq
    start('t2', 'b'); const s4 = useSessionState.getState().get('s1').subagentNow!.d1.seq
    expect(s2).toBeGreaterThan(s1)
    expect(s3).toBe(s2)          // more thinking is the same stretch of thinking
    expect(s4).toBeGreaterThan(s3)
  })

  it("another sub-agent's work does not move this one", () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    start('t1', 'npm run build')
    feed({ type: 'assistant_token', delta: 'andet', delegation_id: 'd2' })
    expect(useSessionState.getState().get('s1').subagentNow?.d1.kind).toBe('step')
  })
})

describe('the collapsed line', () => {
  it('shows the command running, not the exit code', async () => {
    const { container } = await collapsed()
    await act(async () => { start('t1', 'cd /x && npm run verify:all 2>&1 | grep PASS') })
    expect(now(container)?.textContent).toContain('npm run verify:all')
    expect(now(container)?.textContent).not.toContain('exit 0')
  })

  it('shows what it is thinking between steps', async () => {
    const { container } = await collapsed()
    await act(async () => { start('t1', 'npm run build'); finish('t1') })
    await act(async () => { think('Bygget er grønt, så jeg går videre til menuen.') })
    expect(now(container)?.textContent).toMatch(/går videre til menuen/)
    expect(container.querySelector('.glyph-shimmer')).toBeTruthy()
  })

  it('shows the END of a long thought, which is where it is now', async () => {
    const { container } = await collapsed()
    await act(async () => { think('Først læser jeg specifikationen. '.repeat(8) + 'Nu skriver jeg menuen.') })
    expect(now(container)?.textContent).toMatch(/Nu skriver jeg menuen/)
  })

  it('a new step slides in: its key changes, so it remounts and the animation runs', async () => {
    const { container } = await collapsed()
    await act(async () => { start('t1', 'npm run build') })
    const a = now(container)?.getAttribute('data-now')
    await act(async () => { finish('t1'); think('tænker') })
    const b = now(container)?.getAttribute('data-now')
    await act(async () => { start('t2', 'npm test') })
    const c = now(container)?.getAttribute('data-now')
    expect(new Set([a, b, c]).size).toBe(3)
    // Redesign A2: motion goes through the g-* classes — the slide-in is g-arrive (was toast-in).
    expect(now(container)?.className).toContain('g-arrive')
  })

  it('thinking updates in place — the same key — instead of re-animating every token', async () => {
    const { container } = await collapsed()
    await act(async () => { think('en ') })
    const a = now(container)?.getAttribute('data-now')
    await act(async () => { think('lang tanke') })
    expect(now(container)?.getAttribute('data-now')).toBe(a)
    expect(now(container)?.textContent).toMatch(/lang tanke/)
  })

  it('says it is working before anything has happened', async () => {
    await collapsed()
    expect(screen.getByText(/working/)).toBeTruthy()
  })
})

describe('folded is the default', () => {
  // "vi skal som standard have sub agents foldet sammen — så kan man selv folde ud". The line above
  // keeps up with the work, so an open thread is the detail you ask for, not what you are handed.
  it('a sub-agent that is working starts folded, and its line is what shows', async () => {
    feed({ type: 'delegation_started', id: 'd1', task: '10 — Menu' })
    start('t1', 'npm run build')
    const { container } = await collapsed()
    expect(now(container)?.textContent).toMatch(/npm run build/)
    expect(screen.queryByText(/Opening/)).toBeNull()                 // no thread was asked for
    expect(screen.getAllByRole('button')[0].getAttribute('aria-expanded')).toBe('false')
  })

  it('one click opens it, and it stays open when the sub-agent finishes', async () => {
    vi.spyOn(useDelegations.getState(), 'open').mockResolvedValue(undefined)
    feed({ type: 'delegation_started', id: 'd1', task: '10 — Menu' })
    const row = (status: string) =>
      ({ id: '1', role: 'subagent', content: '10 — Menu', refId: 'd1', status, ms: 1000 }) as any
    const { rerender } = render(<Bubble {...noop} sessionId="s1" m={row('running')} />)
    await act(async () => { fireEvent.click(screen.getAllByRole('button')[0]) })
    expect(screen.getAllByRole('button')[0].getAttribute('aria-expanded')).toBe('true')
    await act(async () => { rerender(<Bubble {...noop} sessionId="s1" m={row('done')} />) })
    expect(screen.getAllByRole('button')[0].getAttribute('aria-expanded')).toBe('true')
  })
})

// Carried over from ASignOfLife.test.tsx, whose other tests described the line this replaces —
// `tool · summary`, the version that read "shell · exit 0" on every step.
describe('what stays the same', () => {
  it("ignores another sub-agent's work entirely", async () => {
    feed({ type: 'delegation_started', id: 'd2', task: 'En anden' })
    feed({ type: 'tool_call_start', id: 'x1', tool: 'shell',
           args_raw: JSON.stringify({ command: 'andet arbejde' }), delegation_id: 'd2' })
    await collapsed()
    expect(screen.queryByText(/andet arbejde/)).toBeNull()
    expect(screen.getByText(/working/)).toBeTruthy()
  })

  it('a finished sub-agent says how it went and how long it took, not what it last did', async () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    start('t1', 'npm run build')
    render(<Bubble {...noop} sessionId="s1"
      m={{ id: '1', role: 'subagent', content: 'Færdig', refId: 'd1', ms: 94000, status: 'done' } as any} />)
    expect(screen.getByText('1m 34s')).toBeTruthy()
    expect(screen.queryByText(/npm run build/)).toBeNull()
  })
})
