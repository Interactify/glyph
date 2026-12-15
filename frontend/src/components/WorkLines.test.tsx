// @vitest-environment jsdom
import { describe, it, expect } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { Message } from '../store/sessionState'
import { groupBursts, type Burst, type WorkFold } from '../lib/workFold'
import { BurstLine, WorkLine } from './WorkLines'

let n = 0
const tool = (t: string, extra: Partial<Message> = {}): Message =>
  ({ id: `t${++n}`, role: 'tool', content: '', tool: t, status: 'done', at: n * 1000, ms: 100, ...extra })
const renderRow = (m: Message) => <div data-row-id={m.id}>{m.tool}-{m.id}</div>

describe('BurstLine', () => {
  it('says what the burst did, and opens to every row', () => {
    const rows = [tool('shell'), tool('shell'), tool('files', { status: 'error' }), tool('shell')]
    const b = groupBursts(rows)[0] as Burst
    const { container } = render(<BurstLine b={b} renderRow={renderRow} />)
    const btn = screen.getByRole('button')
    expect(btn.textContent).toMatch(/4 steps · shell 3 · files 1 · .* · 1 failed/)
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    expect(container.querySelectorAll('[data-row-id]')).toHaveLength(0)
    fireEvent.click(btn)
    expect(btn.getAttribute('aria-expanded')).toBe('true')
    expect(container.querySelectorAll('[data-row-id]')).toHaveLength(4)
  })

  it('a step still running shows under the closed line', () => {
    const live = tool('shell', { status: 'running', ms: undefined })
    const b = groupBursts([tool('shell'), live])[0] as Burst
    const { container } = render(<BurstLine b={b} renderRow={renderRow} />)
    expect([...container.querySelectorAll('[data-row-id]')].map((e) => e.getAttribute('data-row-id'))).toEqual([live.id])
  })
})

describe('WorkLine', () => {
  it('says how long the work took and how much there was', () => {
    const w: WorkFold = { kind: 'work', key: 'work:x', items: [tool('shell')], steps: 23, notes: 6, failed: 0, ms: 554_000 }
    render(<WorkLine w={w} renderRow={renderRow} />)
    expect(screen.getByRole('button').textContent).toContain('Took 9m 14s · 23 steps · 6 notes')
  })

  it('opens to its rows, with bursts as their own lines', () => {
    const w: WorkFold = { kind: 'work', key: 'work:y', items: groupBursts([tool('shell'), tool('shell')]), steps: 2, notes: 0, failed: 0 }
    const { container } = render(<WorkLine w={w} renderRow={renderRow} />)
    fireEvent.click(screen.getByRole('button'))
    expect(screen.getAllByRole('button')[1].textContent).toContain('2 steps · shell 2')
    expect(container.querySelectorAll('[data-row-id]')).toHaveLength(0)
  })

  it('a failed step is said on the closed line', () => {
    const w: WorkFold = { kind: 'work', key: 'work:z', items: [], steps: 3, notes: 0, failed: 2 }
    render(<WorkLine w={w} renderRow={renderRow} />)
    expect(screen.getByRole('button').textContent).toContain('2 failed')
  })
})

describe('BurstLine — calls running side by side', () => {
  it('every step still running shows under the closed line, not only the last', () => {
    const a = tool('shell', { status: 'running', ms: undefined })
    const b2 = tool('files', { status: 'running', ms: undefined })
    const b = groupBursts([tool('shell'), a, b2])[0] as Burst
    const { container } = render(<BurstLine b={b} renderRow={renderRow} />)
    expect([...container.querySelectorAll('[data-row-id]')].map((e) => e.getAttribute('data-row-id'))).toEqual([a.id, b2.id])
  })
})
