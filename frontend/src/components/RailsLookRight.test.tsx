import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { ActivityRail } from './ActivityRail'
import { ActivityPanel } from './ActivityPanel'
import { ActivityRow } from './ActivityRow'
import { QueuePanel, QueueMini } from './QueuePanel'
import { useQueue } from '../store/queue'
import { useLlmQueue } from '../store/llmQueue'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
vi.mock('../lib/api')

// Redesign A2 Task 3 — the activity and queue rails: eyebrow headers, and one-line rows that read
// like the conversation's tool rows (lib/status STATUS_GLYPH leading, ✓ only for done).

const Q = (id: string, status: string) =>
  ({ session_id: id, title: `Run ${id}`, status, project_id: 'p1', project: 'Alpha' })

beforeEach(() => {
  useQueue.setState({ items: [], paused: false } as any)
  useLlmQueue.setState({ calls: [], load: async () => {} } as any)
  useSessionState.setState({ slices: {} } as any)
})

const glyph = (el: Element) => el.querySelector('[data-status-glyph]') as HTMLElement

describe('the activity rail', () => {
  const renderRail = () =>
    render(<ActivityRail sessionId="s1" onOpenSession={vi.fn()} onNavigate={vi.fn()} open={true} />)

  it('heads its sections as eyebrows', () => {
    renderRail()
    expect(screen.getByText('Queue').closest('.eyebrow')).not.toBeNull()
    expect(screen.getByText('Activity').closest('.eyebrow')).not.toBeNull()
  })

  it('shows the queue as one-line rows led by their status glyph', () => {
    useQueue.setState({ items: [Q('a', 'running'), Q('b', 'queued')] } as any)
    renderRail()
    const running = screen.getByText('Run a').closest('button')!
    const queued = screen.getByText('Run b').closest('button')!
    expect(running.className).toContain('g-row')
    expect(glyph(running).textContent).toBe('■')
    expect(glyph(running).className).toContain('g-blink')
    expect(glyph(running).getAttribute('aria-label')).toBe('running')
    expect(glyph(queued).getAttribute('aria-label')).toBe('queued')
    expect(glyph(queued).textContent).not.toBe('✓')
  })

  it('still renders nothing while closed (Task 0)', () => {
    const { container } = render(<ActivityRail sessionId="s1" onOpenSession={vi.fn()} onNavigate={vi.fn()} open={false} />)
    expect(container).toBeEmptyDOMElement()
  })
})

describe('an activity row', () => {
  it('reads like a conversation tool row: glyph, tool, what, duration — on one line', () => {
    const { container } = render(<ActivityRow sessionId="s1" row={{
      id: 'r1', tool: 'shell', args: '{"command":"ls"}', status: 'done', summary: 'exit 0', ms: 400, at: 1_700_000_000_000,
    } as any} />)
    const line = container.querySelector('[data-activity-line]') as HTMLElement
    expect(line.className).toContain('g-row')
    expect(glyph(line).textContent).toBe('✓')
    expect(glyph(line).className).toContain('text-[var(--success)]')
    expect(screen.getByText('shell').className).toContain('text-[var(--accent-2)]')
    expect(screen.getByText('400ms').className).toContain('text-[var(--faint)]')
    // one line: nothing under it until it is opened (the time is the line's tooltip)
    expect(line.nextElementSibling).toBeNull()
    expect(line.getAttribute('title')).toBeTruthy()
  })

  it('a failed step leads with ✗, never ✓, and keeps how it ended on the same line', () => {
    const { container } = render(<ActivityRow sessionId="s1" row={{
      id: 'e1', tool: 'shell', args: '{"command":"make"}', status: 'error', summary: 'exit 2',
    } as any} />)
    const line = container.querySelector('[data-activity-line]') as HTMLElement
    expect(glyph(line).textContent).toBe('✗')
    expect(glyph(line).className).toContain('text-[var(--danger)]')
    expect(line.contains(screen.getByText('exit 2'))).toBe(true)
  })

  it('a running step blinks its ■ under the scan band', () => {
    const { container } = render(<ActivityRow sessionId="s1" row={{
      id: 'r2', tool: 'shell', args: '{"command":"npm test"}', status: 'running',
    } as any} />)
    const line = container.querySelector('[data-activity-line]') as HTMLElement
    expect(glyph(line).textContent).toBe('■')
    expect(glyph(line).className).toContain('g-blink')
    expect(line.className).toContain('g-scan')
  })

  it('opens onto its details, with the time, on a click', () => {
    render(<ActivityRow sessionId="s1" row={{
      id: 'r1', tool: 'shell', args: '{"command":"ls"}', status: 'done', summary: 'exit 0',
      result: { ok: true, exit_code: 0, stdout: 'x', stderr: '' }, at: 1_700_000_000_000,
    } as any} />)
    fireEvent.click(screen.getByText('shell'))
    expect(screen.getByText('Command')).toBeTruthy()
  })
})

describe('the activity view', () => {
  it('heads itself in the eyebrow voice', () => {
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE } } } as any)
    render(<ActivityPanel sessionId="s1" />)
    expect(screen.getByRole('heading', { name: 'Activity' }).className).toContain('eyebrow')
  })
})

describe('the queue', () => {
  it('heads the queue view in the eyebrow voice, with one-line glyph rows', () => {
    useQueue.setState({ items: [Q('a', 'running'), Q('b', 'queued')] } as any)
    render(<QueuePanel onOpenSession={vi.fn()} />)
    expect(screen.getByRole('heading', { name: 'Queue' }).className).toContain('eyebrow')
    const row = screen.getByText('Run a').closest('[data-queue-row]') as HTMLElement
    expect(row.className).toContain('g-row')
    expect(glyph(row).getAttribute('aria-label')).toBe('running')
  })

  it('the sidebar queue heads itself as an eyebrow and leads each row with its glyph', () => {
    useQueue.setState({ items: [Q('a', 'running'), Q('b', 'queued')] } as any)
    render(<QueueMini onOpenSession={vi.fn()} />)
    expect(screen.getByText('Queue').closest('.eyebrow')).not.toBeNull()
    const running = screen.getByText('Run a').closest('button')!
    expect(running.className).toContain('g-row')
    expect(glyph(running).getAttribute('aria-label')).toBe('running')
    expect(glyph(screen.getByText('Run b').closest('button')!).getAttribute('aria-label')).toBe('queued')
  })
})
