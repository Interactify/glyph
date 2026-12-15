import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const parseCronWords = vi.fn()
vi.mock('../lib/api', () => ({ api: {
  parseCronWords: (...a: unknown[]) => parseCronWords(...a),
  getCrons: vi.fn(async () => []),
} }))

import { CronPanel } from './CronPanel'
import { useCrons } from '../store/crons'

const ROWS = [
  { id: 'r1', project_id: 'p1', task_text: 'look for ideas', interval_seconds: 0, enabled: 1,
    next_run: 1790000000, words: 'every Monday morning', work: 'ideas',
    describe: 'Mondays at 08:00 (Europe/Copenhagen)', next_run_local: 'Mon 2026-09-28 08:00 CEST' },
  { id: 'c1', project_id: 'p1', task_text: 'nightly backup', interval_seconds: 3600, enabled: 1, next_run: 1 },
]

describe('CronPanel', () => {
  beforeEach(() => {
    parseCronWords.mockReset()
    useCrons.setState({ crons: ROWS as never, load: vi.fn(async () => {}) })
  })

  it('has no minutes input: when is said in words', () => {
    const { container } = render(<CronPanel projectId="p1" />)
    expect(container.querySelector('input[type="number"]')).toBeNull()
    expect(screen.getByText('When — in your words')).toBeInTheDocument()
  })

  it('previews the words, including the time it assumed', async () => {
    parseCronWords.mockResolvedValue({
      ok: true, kind: 'weekly', tz: 'Europe/Copenhagen', assumed: ['time of day: 08:00'],
      describe: 'Mondays at 08:00 (Europe/Copenhagen) — you did not say a time; 08:00 assumed',
      next_runs: ['Mon 2026-09-28 08:00 CEST', 'Mon 2026-10-05 08:00 CEST', 'Mon 2026-10-12 08:00 CEST'],
    })
    render(<CronPanel projectId="p1" />)
    fireEvent.change(screen.getByPlaceholderText(/every Monday morning/), { target: { value: 'every Monday' } })
    await waitFor(() => expect(screen.getByText(/08:00 assumed/)).toBeInTheDocument())
    expect(parseCronWords).toHaveBeenCalledWith('every Monday')
    expect(screen.getByText('next: Mon 2026-09-28 08:00 CEST')).toBeInTheDocument()
  })

  it('says what the words leave out, and adds nothing', async () => {
    parseCronWords.mockResolvedValue({ ok: false, missing: 'how often', words: 'sometimes' })
    render(<CronPanel projectId="p1" />)
    fireEvent.change(screen.getByPlaceholderText('Task to run on a schedule…'), { target: { value: 'tidy' } })
    fireEvent.change(screen.getByPlaceholderText(/every Monday morning/), { target: { value: 'sometimes' } })
    await waitFor(() => expect(screen.getByText(/do not say how often/)).toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled()
  })

  it('a row shows the words, the work and the next run; an old interval row reads as before', () => {
    render(<CronPanel projectId="p1" />)
    expect(screen.getByText('“every Monday morning”')).toBeInTheDocument()
    expect(screen.getByText('ideas')).toBeInTheDocument()
    expect(screen.getByText('Mon 2026-09-28 08:00 CEST')).toBeInTheDocument()
    expect(screen.getByText('every 1 h')).toBeInTheDocument()
  })

  it('Run now is a row action', async () => {
    const runNow = vi.fn(async () => '')
    useCrons.setState({ runNow })
    render(<CronPanel projectId="p1" />)
    const row = document.querySelector('[data-cron-row="r1"]') as HTMLElement
    fireEvent.click(row.querySelector('button[aria-label="Schedule actions"]') as HTMLElement)
    await act(async () => { fireEvent.click(screen.getByText('Run now')) })
    expect(runNow).toHaveBeenCalledWith('r1')
  })
})
