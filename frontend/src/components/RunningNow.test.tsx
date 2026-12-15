// @vitest-environment jsdom
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { useSessionState, EMPTY_SLICE, type Message, type ActivityRow } from '../store/sessionState'
import { describeStep } from '../lib/describeStep'
import { RunningNow, stripRows } from './RunningNow'

const base = { running: false, model: 'GLM-5.3', runStartedAt: 0, heldLine: null, messages: [] as Message[],
               activity: [] as ActivityRow[], draft: '', reasoningDraft: '', subagentNow: {} }
const sub = (id: string, status: Message['status'], extra: Partial<Message> = {}): Message =>
  ({ id: `row-${id}`, role: 'subagent', content: `Task ${id}`, refId: id, status, at: 1000, ...extra })
const shell: ActivityRow = { id: 'c1', tool: 'shell', args: JSON.stringify({ command: 'php artisan test' }),
                             status: 'running', summary: '', at: 1000, delegation_id: null }

describe('stripRows', () => {
  it('nothing runs: nothing to show', () => {
    expect(stripRows(base)).toEqual([])
  })

  it('the main run says the first thing that applies', () => {
    const run = { ...base, running: true, runStartedAt: 1000 }
    expect(stripRows(run)[0]).toMatchObject({ kind: 'main', label: 'GLM-5.3', now: 'waiting for the model…', since: 1000 })
    expect(stripRows({ ...run, draft: 'Svar' })[0].now).toBe('writing…')
    expect(stripRows({ ...run, draft: 'Svar', reasoningDraft: 'hm' })[0].now).toBe('thinking…')
    expect(stripRows({ ...run, reasoningDraft: 'hm', activity: [shell] })[0].now).toBe(describeStep(shell))
    expect(stripRows({ ...run, activity: [shell], heldLine: 'waiting — an image is rendering' })[0])
      .toMatchObject({ now: 'waiting — an image is rendering', tone: 'warn' })
  })

  it('a sub-agent\'s step is not the main run\'s', () => {
    const run = { ...base, running: true, activity: [{ ...shell, delegation_id: 'd1' }] }
    expect(stripRows(run)[0].now).toBe('waiting for the model…')
  })

  it('one row per sub-agent still working; the main run waits for them', () => {
    const rows = stripRows({ ...base, running: true,
      messages: [sub('d1', 'running'), sub('d2', 'landing'), sub('d3', 'done'), sub('d4', 'running', { playbook: 'review' })] })
    expect(rows.map((r) => r.kind)).toEqual(['main', 'subagent', 'subagent', 'subagent'])
    expect(rows[0].now).toBe('waiting for 2 sub-agents')
    expect(rows[1]).toMatchObject({ label: 'Task d1', now: 'working…', since: 1000 })
    expect(rows[2].now).toBe('waiting to land')
    expect(rows[3].label).toBe('review · Task d4')
  })

  it('a sub-agent says what it is doing now', () => {
    const step = { ...shell, id: 's9', delegation_id: 'd1' }
    const rows = stripRows({ ...base, messages: [sub('d1', 'running')], activity: [step],
      subagentNow: { d1: { kind: 'step', stepId: 's9', text: '', seq: 1 } } })
    expect(rows[0].now).toBe(describeStep(step))
    const thinking = stripRows({ ...base, messages: [sub('d1', 'running')],
      subagentNow: { d1: { kind: 'thinking', text: 'Først læser jeg. Så kører jeg testene.', seq: 2 } } })
    expect(thinking[0].now).toBe('thinking · Så kører jeg testene.')
  })

  it('a running second opinion is a row too', () => {
    const so = sub('v1', 'running', { content: 'Second opinion', playbook: 'review' })
    expect(stripRows({ ...base, messages: [so] })).toHaveLength(1)
  })
})

describe('RunningNow', () => {
  const seed = (extra: object) =>
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, ...extra } } })
  beforeEach(() => useSessionState.setState({ slices: {} }))
  afterEach(() => vi.useRealTimers())

  it('shows nothing while nothing runs', () => {
    seed({})
    const { container } = render(<RunningNow sessionId="s1" openId={null} onToggle={() => {}} onMain={() => {}} />)
    expect(container.innerHTML).toBe('')
  })

  it('a click on a sub-agent opens its thread; Esc closes it; the main row goes to the end', () => {
    seed({ running: true, runStartedAt: Date.now(), messages: [sub('d1', 'running')] })
    const onToggle = vi.fn()
    const onMain = vi.fn()
    const { rerender } = render(<RunningNow sessionId="s1" openId={null} onToggle={onToggle} onMain={onMain} />)
    fireEvent.click(screen.getByText('Task d1'))
    expect(onToggle).toHaveBeenCalledWith('d1')
    fireEvent.click(screen.getByText('Glyph'))  // no model known: the main row is Glyph
    expect(onMain).toHaveBeenCalled()
    rerender(<RunningNow sessionId="s1" openId="d1" onToggle={onToggle} onMain={onMain}><div>the thread</div></RunningNow>)
    expect(screen.getByText('the thread')).toBeTruthy()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onToggle).toHaveBeenLastCalledWith('d1')
  })

  it('stays while its drawer is open, after everything has stopped', () => {
    seed({ running: false, messages: [sub('d1', 'done')] })
    render(<RunningNow sessionId="s1" openId="d1" onToggle={() => {}} onMain={() => {}}><div>the thread</div></RunningNow>)
    expect(screen.getByText('the thread')).toBeTruthy()
  })

  it('counts how long each has been at it', () => {
    vi.useFakeTimers()
    vi.setSystemTime(100_000)
    seed({ messages: [sub('d1', 'running', { at: 100_000 - 65_000 })] })
    render(<RunningNow sessionId="s1" openId={null} onToggle={() => {}} onMain={() => {}} />)
    expect(screen.getByText('1m 5s')).toBeTruthy()
    act(() => { vi.advanceTimersByTime(1000) })
    expect(screen.getByText('1m 6s')).toBeTruthy()
  })
})

describe('the main row\'s clock', () => {
  it('counts the whole piece of work, not since the last sub-agent or nudge run started', () => {
    const rows = stripRows({ ...base, running: true, runStartedAt: 90_000, workingSince: 10_000 })
    expect(rows[0].since).toBe(10_000)
  })
  it('falls back to the run\'s own start', () => {
    expect(stripRows({ ...base, running: true, runStartedAt: 90_000 })[0].since).toBe(90_000)
  })
  it('a sub-agent starting does not reset it (through the store)', () => {
    useSessionState.setState({ slices: {} })
    const h = (e: any) => useSessionState.getState().handleEvent({ ...e, session_id: 's7' })
    h({ type: 'session_status', status: 'running' })
    h({ type: 'run_started', task: 't' })
    const before = useSessionState.getState().get('s7').workingSince
    h({ type: 'run_started', task: 'sub', delegation_id: 'd1' })
    expect(useSessionState.getState().get('s7').workingSince).toBe(before)
  })
})

describe('Esc', () => {
  it('leaves the drawer alone when something else already answered the key', () => {
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running: true, messages: [sub('d1', 'running')] } } })
    const onToggle = vi.fn()
    render(<RunningNow sessionId="s1" openId="d1" onToggle={onToggle} onMain={() => {}}><div>t</div></RunningNow>)
    const ev = new KeyboardEvent('keydown', { key: 'Escape', cancelable: true })
    ev.preventDefault()           // the composer's slash menu, a dialog, a popover closed itself
    window.dispatchEvent(ev)
    expect(onToggle).not.toHaveBeenCalled()
  })
})

describe('a sub-agent\'s label', () => {
  it('names its playbook in words, and not when its title already says it', () => {
    const rows = stripRows({ ...base, messages: [
      sub('v1', 'running', { content: 'Second opinion', playbook: 'second-opinion' }),
      sub('r1', 'running', { content: 'Market scan', playbook: 'deep-research' }),
    ] })
    expect(rows.map((r) => r.label)).toEqual(['Second opinion', 'deep research · Market scan'])
  })
})

describe('Esc while a dialog is open', () => {
  it('answers the dialog, not the drawer behind it', () => {
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running: true, messages: [sub('d1', 'running')] } } })
    const onToggle = vi.fn()
    render(<>
      <RunningNow sessionId="s1" openId="d1" onToggle={onToggle} onMain={() => {}}><div>t</div></RunningNow>
      <div role="dialog" aria-modal="true" aria-label="Revert changes?" />
    </>)
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onToggle).not.toHaveBeenCalled()
  })
})

describe('a playbook named in a title by accident', () => {
  it('is matched on whole words: "review" is not in "Preview the build"', () => {
    const rows = stripRows({ ...base, messages: [sub('p1', 'running', { content: 'Preview the build', playbook: 'review' })] })
    expect(rows[0].label).toBe('review · Preview the build')
  })
})
