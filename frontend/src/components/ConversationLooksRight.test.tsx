// @vitest-environment jsdom
/**
 * Redesign A2, Task 1 — the conversation looks and moves like the "A · Terminal Night" artboard.
 *
 * jsdom does not run Tailwind or the motion keyframes, so these read what each part RENDERS: its
 * g-* motion classes, its token-valued styles and classes, its glyphs. Two rules ride along and are
 * tested here as hard as the look: a row's glyph must not lie (a failed call never shows ✓, a running
 * one never reads as done), and the motion classes are static except at the moment a status flips.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import { useSessionState, type Message } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import { useClarify } from '../store/clarify'
import { useApprovals } from '../store/approvals'
import { usePasswords } from '../store/passwords'
import { useVerify } from '../store/verify'
import { api } from '../lib/api'
import { Bubble, ThinkingBubble } from './ConversationPane'
import { ToolActionRow, type ToolActionData } from './ToolAction'
import { ClarifyPrompt } from './ClarifyPrompt'
import { AreaPrompt } from './AreaPrompt'
import { ActionsSection } from './Actions'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
  vi.spyOn(api, 'delegationBehaviours').mockResolvedValue([] as any)
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {}, openError: {} } as any)
})
afterEach(() => { vi.useRealTimers() })

const feed = (ev: any) => useSessionState.getState().handleEvent({ ...ev, session_id: 's1' })

describe("the person's message", () => {
  const msg = (at?: number): Message => ({ id: 'u1', role: 'user', content: 'Undersøg render-noden', at })

  it('is a bordered box on --panel, right-aligned, at most 620px, prefixed › in the accent', () => {
    const { container } = render(<Bubble {...noop} m={msg(Date.now())} />)
    const box = screen.getByText('Undersøg render-noden').closest('[data-user-message]') as HTMLElement
    expect(box).toBeTruthy()
    expect(box.className).toContain('bg-[var(--panel)]')
    expect(box.className).toContain('border-[var(--border-soft)]')
    const prefix = box.querySelector('[aria-hidden="true"]') as HTMLElement
    expect(prefix.textContent).toBe('›')
    expect(prefix.className).toContain('text-[var(--accent)]')
    const outer = container.firstElementChild as HTMLElement
    expect(outer.className).toContain('ml-auto')
    expect(outer.className).toContain('max-w-[620px]')
  })

  it('arrives (g-arrive) when it is just sent', () => {
    render(<Bubble {...noop} m={msg(Date.now())} />)
    const box = screen.getByText('Undersøg render-noden').closest('[data-user-message]') as HTMLElement
    expect(box.className).toContain('g-arrive')
  })

  it('does not replay the arrival for history read back from the server', () => {
    render(<Bubble {...noop} m={msg(Date.now() - 3_600_000)} />)
    const box = screen.getByText('Undersøg render-noden').closest('[data-user-message]') as HTMLElement
    expect(box.className).not.toContain('g-arrive')
  })
})

describe("Glyph's reply", () => {
  it('reads as prose, not a bubble: no panel box around it', () => {
    const { container } = render(<Bubble {...noop} m={{ id: 'a1', role: 'assistant', content: '## Plan\n\nText' }} />)
    expect(container.querySelector('.bg-\\[var\\(--panel\\)\\]')).toBeNull()
    // a section heading in the text colour, sized above the body (9/10, direction A)
    expect(screen.getByRole('heading', { name: 'Plan' }).style.color).toBe('var(--text)')
  })

  it('while it streams, ends with ONE g-cursor block, after the last of the text', () => {
    const { container } = render(<ThinkingBubble text={'first line\nsecond line'} />)
    const cursors = container.querySelectorAll('.g-cursor')
    expect(cursors.length).toBe(1)
    const cursor = cursors[0]
    expect(cursor.getAttribute('aria-hidden')).toBe('true')
    // Nothing comes after it: it is the end of the reply.
    expect(cursor.nextSibling).toBeNull()
    expect(cursor.previousSibling?.textContent).toBe('first line\nsecond line')
  })
})

describe('a tool call', () => {
  const done: ToolActionData = { tool: 'shell', args: '{"command":"rg -n handbrake src/"}', status: 'done', ms: 400, summary: 'exit 0' }

  it('is ONE line: ✓, the tool in accent-2, the argument in --muted, the duration right-aligned in --faint', () => {
    const { container } = render(<ToolActionRow action={done} />)
    const row = container.querySelector('button')!
    const glyph = row.querySelector('[data-status-glyph]') as HTMLElement
    expect(glyph.textContent).toBe('✓')
    expect(glyph.getAttribute('aria-label')).toBe('done')
    expect(screen.getByText('shell').className).toContain('text-[var(--accent-2)]')
    expect(screen.getByText('rg -n handbrake src/').className).toContain('text-[var(--muted)]')
    const ms = screen.getByText('400ms')
    expect(ms.className).toContain('text-[var(--faint)]')
    expect(ms.className).toContain('ml-auto')
    // One line: nothing is rendered under the folded row until it is opened.
    expect(row.parentElement!.children.length).toBe(1)
  })

  it('a failed call shows ✗, never ✓', () => {
    render(<ToolActionRow action={{ ...done, status: 'error', summary: 'exit 1' }} />)
    const glyph = document.querySelector('[data-status-glyph]') as HTMLElement
    expect(glyph.textContent).toBe('✗')
    expect(glyph.getAttribute('aria-label')).toBe('failed')
    expect(document.body.textContent).not.toContain('✓')
  })

  it('a running call is the scan band — no ✓, no duration', () => {
    const { container } = render(<ToolActionRow action={{ ...done, status: 'running', ms: null }} />)
    const row = container.querySelector('button')!
    expect(row.className).toContain('g-scan')
    expect(document.body.textContent).not.toContain('✓')
    expect(document.body.textContent).not.toContain('400ms')
  })

  it('a finished or failed call does not scan', () => {
    const { container } = render(<ToolActionRow action={done} />)
    expect(container.querySelector('.g-scan')).toBeNull()
  })

  it('flips with g-done when a running call finishes — and only then', () => {
    const { container, rerender } = render(<ToolActionRow action={{ ...done, status: 'running' }} />)
    expect(container.querySelector('.g-done')).toBeNull()
    rerender(<ToolActionRow action={done} />)
    const glyph = container.querySelector('[data-status-glyph]') as HTMLElement
    expect(glyph.textContent).toBe('✓')
    expect(glyph.className).toContain('g-done')
  })

  it('a call already finished when it is shown does not pop (history does not replay)', () => {
    const { container } = render(<ToolActionRow action={done} />)
    expect(container.querySelector('.g-done')).toBeNull()
    expect(container.querySelector('.g-fail')).toBeNull()
  })

  it('flips with g-fail when a running call fails', () => {
    const { container, rerender } = render(<ToolActionRow action={{ ...done, status: 'running' }} />)
    rerender(<ToolActionRow action={{ ...done, status: 'error' }} />)
    expect(container.querySelector('button')!.className).toContain('g-fail')
    expect(container.querySelector('.g-done')).toBeNull()
  })

  it('keeps the details one click away, with the time it ran', () => {
    const at = new Date(2026, 8, 24, 10, 4, 5).getTime()
    render(<ToolActionRow action={{ ...done, at }} />)
    const row = screen.getByText('shell').closest('button')!
    expect(row.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(row)
    expect(row.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText('Command')).toBeTruthy()
    expect(screen.getByText(/10:04/)).toBeTruthy()
  })

  it('is a g-row with the press feel', () => {
    const { container } = render(<ToolActionRow action={done} />)
    expect(container.querySelector('button')!.className).toContain('g-row')
  })
})

describe('a sub-agent line', () => {
  const row = (m: Partial<Message>) =>
    render(<Bubble {...noop} sessionId="s1"
      m={{ id: '1', role: 'subagent', content: 'socket-relay: who listens to error?', refId: 'd1', ...m } as Message} />)

  it('while it runs: ◆ in purple, the scan band, the task', () => {
    const { container } = row({ status: 'running' })
    const btn = container.querySelector('button')!
    const glyph = btn.querySelector('[data-status-glyph]') as HTMLElement
    expect(glyph.textContent).toBe('◆')
    expect(glyph.className).toContain('text-[var(--purple)]')
    expect(btn.className).toContain('g-scan')
    expect(screen.getByText('socket-relay: who listens to error?')).toBeTruthy()
    expect(btn.textContent).not.toContain('✓')
  })

  it('names its playbook, from the delegation_started event', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'socket-relay', playbook: 'research' })
    const m = useSessionState.getState().get('s1').messages.find((x) => x.role === 'subagent')!
    expect(m.playbook).toBe('research')
    render(<Bubble {...noop} sessionId="s1" m={m} />)
    const pb = screen.getByText('research')
    expect(pb.className).toContain('text-[var(--purple)]')
  })

  it('shows nothing in the playbook\'s place when the server sent none', () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'socket-relay' })
    const m = useSessionState.getState().get('s1').messages.find((x) => x.role === 'subagent')!
    expect(m.playbook).toBeUndefined()
    const { container } = render(<Bubble {...noop} sessionId="s1" m={m} />)
    expect(container.querySelector('[data-playbook]')).toBeNull()
  })

  it('counts its elapsed time while it runs, in whole-second steps', async () => {
    vi.useFakeTimers()
    const t0 = new Date(2026, 8, 24, 10, 0, 0).getTime()
    vi.setSystemTime(t0)
    feed({ type: 'delegation_started', id: 'd1', task: 'socket-relay' })
    const m = useSessionState.getState().get('s1').messages.find((x) => x.role === 'subagent')!
    const { container } = render(<Bubble {...noop} sessionId="s1" m={m} />)
    const clock = () => container.querySelector('[data-elapsed]')?.textContent
    expect(clock()).toBe('0s')
    await act(async () => { await vi.advanceTimersByTimeAsync(12_400) })
    expect(clock()).toBe('12s')
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(clock()).toBe('1m 12s')
  })

  it('claims no elapsed time when nobody knows when it started', () => {
    const { container } = row({ status: 'running' })
    expect(container.querySelector('[data-elapsed]')).toBeNull()
  })

  it('done: ✓, no scan, its duration', () => {
    const { container } = row({ status: 'done', ms: 94_000 })
    const btn = container.querySelector('button')!
    expect(btn.querySelector('[data-status-glyph]')!.textContent).toBe('✓')
    expect(btn.className).not.toContain('g-scan')
    expect(screen.getByText('1m 34s')).toBeTruthy()
    expect(container.querySelector('[data-elapsed]')).toBeNull()
  })

  it('failed: ✗, never ✓', () => {
    const { container } = row({ status: 'error', ms: 3000 })
    const glyph = container.querySelector('[data-status-glyph]') as HTMLElement
    expect(glyph.textContent).toBe('✗')
    expect(container.textContent).not.toContain('✓')
  })

  it('stopped: neither ✓ nor ✗', () => {
    const { container } = row({ status: 'stopped', ms: 3000 })
    expect(container.textContent).not.toContain('✓')
    expect(container.textContent).not.toContain('✗')
  })

  it('flips to ✓ with g-done when it finishes while you watch', () => {
    const m = { id: '1', role: 'subagent', content: 'x', refId: 'd1' } as Message
    const { container, rerender } = render(<Bubble {...noop} sessionId="s1" m={{ ...m, status: 'running' }} />)
    rerender(<Bubble {...noop} sessionId="s1" m={{ ...m, status: 'done', ms: 1000 }} />)
    const glyph = container.querySelector('[data-status-glyph]') as HTMLElement
    expect(glyph.textContent).toBe('✓')
    expect(glyph.className).toContain('g-done')
  })

  it('what it is doing now slides in with g-arrive', async () => {
    feed({ type: 'delegation_started', id: 'd1', task: 'x' })
    const m = useSessionState.getState().get('s1').messages.find((x) => x.role === 'subagent')!
    const { container } = render(<Bubble {...noop} sessionId="s1" m={m} />)
    await act(async () => {
      feed({ type: 'tool_call_start', id: 't1', tool: 'shell', args_raw: '{"command":"npm test"}', delegation_id: 'd1' })
    })
    expect(container.querySelector('[data-now]')!.className).toContain('g-arrive')
  })
})

describe('a note', () => {
  it('is one quiet line with an eyebrow label, not a card or a centred grey paragraph', () => {
    const { container } = render(<Bubble {...noop}
      m={{ id: 'n1', role: 'note', content: 'Second opinion (qwen-27b):\n\n4 confirmed, 1 refuted.' }} />)
    const line = container.firstElementChild as HTMLElement
    expect(line.className).not.toContain('border')
    expect(line.className).not.toContain('text-center')
    expect(line.className).not.toContain('mx-auto')
    const eyebrow = line.querySelector('.eyebrow') as HTMLElement
    expect(eyebrow.textContent).toBe('Second opinion (qwen-27b)')
    expect(screen.getByText('4 confirmed, 1 refuted.')).toBeTruthy()      // its first line, folded
  })

  it('a plain notice is labelled Note, and keeps every word', () => {
    const { container } = render(<Bubble {...noop} m={{ id: 'n2', role: 'note', content: '⚠ Konteksten er ved at være fuld' }} />)
    expect(container.querySelector('.eyebrow')!.textContent).toBe('Note')
    expect(screen.getByText('⚠ Konteksten er ved at være fuld')).toBeTruthy()
  })
})

describe('a question card', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
    useClarify.setState({ pending: [] })
  })

  it('is bordered in warn and blinks (g-wait) until answered', () => {
    const { container } = render(<ClarifyPrompt id="c1" question="Må jeg køre npm test?" options={['Yes', 'No']} />)
    const card = container.firstElementChild as HTMLElement
    expect(card.className).toContain('g-wait')
    expect(card.className).toContain('border-[var(--warn-border)]')
  })

  it('its decision button is warn-filled with g-press; its options are ghost buttons with g-press', () => {
    render(<ClarifyPrompt id="c1" question="Which?" options={['Yes', 'No']} />)
    for (const o of ['Yes', 'No']) {
      const b = screen.getByText(o).closest('button')!
      expect(b.className).toContain('g-press')
      expect(b.className).toContain('bg-transparent')
    }
    const answer = screen.getByText(/^Answer/).closest('button')!
    expect(answer.className).toContain('bg-[var(--warn)]')
    expect(answer.className).toContain('g-press')
  })

  it('the multi-question card waits the same way', () => {
    const { container } = render(<AreaPrompt id="a1" area="Art" intro="" questions={[{ question: 'Units', options: ['1', '2'] }] as any} />)
    const card = container.firstElementChild as HTMLElement
    expect(card.className).toContain('g-wait')
    expect(screen.getByText(/^Send answers/).closest('button')!.className).toContain('bg-[var(--warn)]')
  })
})

describe('an approval and a password card', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
    usePasswords.setState({ pending: [] })
    useApprovals.setState({ pending: [] })
    useVerify.setState({ escalations: [] })
  })

  it('an approval waits in warn: Approve warn-filled, Reject a ghost, both pressable', () => {
    useApprovals.setState({ pending: [{ id: 'a1', command: 'rm -rf build' }] })
    render(<ActionsSection />)
    const card = screen.getByText('rm -rf build').closest('.g-wait') as HTMLElement
    expect(card).toBeTruthy()
    expect(card.className).toContain('border-[var(--warn-border)]')
    const yes = screen.getByText('Approve').closest('button')!
    const no = screen.getByText('Reject').closest('button')!
    expect(yes.className).toContain('bg-[var(--warn)]')
    expect(yes.className).toContain('g-press')
    expect(no.className).toContain('bg-transparent')
    expect(no.className).toContain('g-press')
  })

  it('a password card waits in warn, and its Send is the warn-filled decision', () => {
    usePasswords.setState({ pending: [{ id: 'p1', prompt: 'sudo password for prod' }] })
    render(<ActionsSection />)
    const card = screen.getByText('sudo password for prod').closest('.g-wait') as HTMLElement
    expect(card).toBeTruthy()
    const send = screen.getByText('Send').closest('button')!
    expect(send.className).toContain('bg-[var(--warn)]')
    expect(send.className).toContain('g-press')
  })
})

// Direction B (16/10): what the person reads is set in the reading face; the machine voice is not.
describe('prose is in the reading face', () => {
  it('the person\'s message, the live reply and the answer', () => {
    const { container } = render(<>
      <Bubble m={{ id: 'u', role: 'user', content: 'Kør fase 3' }} {...noop} />
      <ThinkingBubble text="Jeg kører" />
      <Bubble m={{ id: 'a', role: 'assistant', content: 'Færdig.' }} {...noop} />
    </>)
    expect(container.querySelector('[data-user-message]')!.className).toContain('prose-face')
    expect(screen.getByText('Jeg kører').closest('.prose-face')).not.toBeNull()
    expect(screen.getByText('Færdig.').closest('.prose-face')).not.toBeNull()
  })
  it('reasoning reads in the reading face too', () => {
    render(<Bubble m={{ id: 'a', role: 'assistant', content: 'x', reasoning: 'Først tjekker jeg testene' }} {...noop} />)
    expect(screen.getByText('Først tjekker jeg testene').closest('.prose-face')).not.toBeNull()
  })
})

describe('a sub-agent row names its playbook as the strip does', () => {
  it('in words, not the slug', () => {
    render(<Bubble {...noop} m={{ id: 'r', role: 'subagent', content: 'Market scan', refId: 'd9', status: 'done', playbook: 'deep-research' }} />)
    expect(screen.getByText('deep research')).toBeTruthy()
  })
  it('not at all when its title already says it', () => {
    const { container } = render(<Bubble {...noop} m={{ id: 'r', role: 'subagent', content: 'Code review of the API', refId: 'd8', status: 'done', playbook: 'code-review' }} />)
    expect(container.querySelector('[data-playbook]')).toBeNull()
  })
})
