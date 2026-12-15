import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { Bubble } from './ConversationPane'
import { api } from '../lib/api'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }
const card = (over: object = {}) => ({ id: 'x', role: 'left_running', content: '', refId: 'm1',
  procs: [{ pid: 10907, name: 'RelicCardinal.exe' }], leftState: 'open', ...over }) as any

afterEach(() => vi.restoreAllMocks())

describe('the card for programs a run left running', () => {
  it('names what is still running and asks before stopping anything', async () => {
    const answer = vi.spyOn(api, 'answerLeftRunning').mockResolvedValue({ ok: true, state: 'stopped' })
    render(<Bubble {...noop} sessionId="s1" m={card()} />)
    expect(screen.getByText('RelicCardinal.exe')).toBeTruthy()
    expect(screen.getByText('pid 10907')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Stop it' }))
    await waitFor(() => expect(answer).toHaveBeenCalledWith('s1', 'm1', 'stop'))
  })

  it('can leave them running', async () => {
    const answer = vi.spyOn(api, 'answerLeftRunning').mockResolvedValue({ ok: true, state: 'kept' })
    render(<Bubble {...noop} sessionId="s1" m={card()} />)
    fireEvent.click(screen.getByRole('button', { name: 'Leave running' }))
    await waitFor(() => expect(answer).toHaveBeenCalledWith('s1', 'm1', 'keep'))
  })

  it('once answered, says what happened and offers nothing more', () => {
    render(<Bubble {...noop} sessionId="s1" m={card({ leftState: 'stopped',
      leftResult: { stopped: [10907], gone: [], kept: [], failed: [] } })} />)
    expect(screen.getByText('Stopped 1.')).toBeTruthy()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('never claims a stop for a pid it left alone', () => {
    render(<Bubble {...noop} sessionId="s1" m={card({ leftState: 'stopped',
      leftResult: { stopped: [], gone: [], kept: [10907], failed: [] } })} />)
    expect(screen.getByText(/left alone/)).toBeTruthy()
    expect(screen.queryByText(/Stopped/)).toBeNull()
  })
})
