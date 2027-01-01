import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DeskHistory } from './DeskHistory'
import { api, type DeskHistoryItem, type DeskRun } from '../lib/api'
import { useDeskPage } from '../store/deskPage'
vi.mock('../lib/api')

const at = (d: string) => new Date(d).getTime() / 1000
const run = (over: Partial<DeskRun>): DeskRun => ({
  id: 'r', kind: 'fix', live: false, started: at('2027-01-01T10:00:00'), ended: at('2027-01-01T10:13:00'),
  outcome: 'done', text: '', ...over })
const issue = (over: Partial<DeskHistoryItem>): DeskHistoryItem => ({
  type: 'issue', slug: 'o__r', number: 45, title: 'The port is not changed', state: 'fixing', mode: 'fix', group: 'now',
  at: at('2027-01-01T11:00:00'), since: at('2027-01-01T11:00:00'), url: 'https://github.com/o/r/issues/45',
  pr_number: 0, pr_url: '', branch: 'beta', opened_at: at('2026-12-31T09:00:00'), found: true, found_in: 'h1',
  merged_at: null, added: null, deleted: null, stopped_why: '', runs: [], ...over } as DeskHistoryItem)
const merged = issue({ number: 44, title: 'Wrong number of results', state: 'closed', group: 'merged', pr_number: 49,
  pr_url: 'https://github.com/o/r/pull/49', merged_at: at('2026-12-31T17:33:00'), at: at('2026-12-31T17:33:00'),
  added: 20, deleted: 8, runs: [run({ id: 't9', kind: 'test_pr', outcome: 'passed', text: 'Both orders work.' })] })
const hunt = { type: 'hunt', slug: 'o__r', at: at('2026-12-31T08:00:00'), area: 'src/tools', filed: [44, 45],
  runs: [run({ id: 'h1', kind: 'hunt', text: 'A file is lost' })] } as DeskHistoryItem

function answer(items: DeskHistoryItem[], over = {}) {
  ;(api.getDeskHistory as any).mockResolvedValue({ ok: true, more: 0, items,
    totals: { found: 23, merged: 21, now: 1, you: 0, closed: 0, off: 0 }, ...over })
}
const row = (n: RegExp) => screen.getByRole('button', { name: n, expanded: false })

describe('DeskHistory — everything the issue desk has made', () => {
  const open = vi.fn()
  beforeEach(() => {
    vi.resetAllMocks()
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2027-01-01T12:00:00') })
    useDeskPage.setState({ pages: {} })
  })
  afterEach(() => vi.useRealTimers())
  const show = () => render(<DeskHistory projectId="p1" onOpenSession={open} />)

  it('counts what was found, merged, is going on and waits for the person', async () => {
    answer([])
    show()
    const totals = await screen.findByLabelText('Totals')
    expect(totals).toHaveTextContent(/Found by Glyph\s*23/)
    expect(totals).toHaveTextContent(/Merged\s*21/)
    expect(totals).toHaveTextContent(/Needs you\s*0/)
    expect(screen.getByText('Nothing yet')).toBeInTheDocument()
  })

  it('points to the settings where the desk has never worked', async () => {
    const settings = vi.fn()
    answer([], { totals: { found: 0, merged: 0, now: 0, you: 0, closed: 0, off: 0 } })
    render(<DeskHistory projectId="p1" onSettings={settings} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open settings' }))
    expect(settings).toHaveBeenCalled()
    expect(screen.queryByLabelText('Totals')).toBeNull()
  })

  it('lists finished work by day, and unfolds to each run, which opens', async () => {
    answer([issue({}), merged, hunt])
    show()
    expect(await screen.findByRole('heading', { name: 'Today' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Yesterday' })).toBeInTheDocument()
    fireEvent.click(row(/#44 Wrong number of results/))
    const steps = screen.getByRole('list', { name: '#44, step by step' })
    expect(steps).toHaveTextContent('Found in a bug hunt')
    expect(steps).toHaveTextContent('Test passed')
    expect(steps).toHaveTextContent('Both orders work.')
    expect(steps).toHaveTextContent('Merged to beta in #49 · +20 −8')
    fireEvent.click(within(steps).getByRole('button', { name: /Open the test/ }))
    expect(open).toHaveBeenCalledWith('p1', 't9')
    fireEvent.click(within(steps).getByRole('button', { name: /Open the bug hunt/ }))
    expect(open).toHaveBeenLastCalledWith('p1', 'h1')
  })

  it('numbers the tries and never marks a failed or silent test as passed', async () => {
    answer([issue({ runs: [run({ id: 'a' }), run({ id: 'b', kind: 'test_pr', outcome: 'problems', text: 'Still wrong' }),
      run({ id: 'c' }), run({ id: 'd', kind: 'test_pr', outcome: 'none' }), run({ id: 'e', live: true, ended: null, outcome: '' })] })])
    show()
    await screen.findByText(/The port is not changed/)
    fireEvent.click(row(/#45/))
    const steps = screen.getByRole('list', { name: '#45, step by step' })
    expect(steps).toHaveTextContent(/Fix · 13 min/)
    expect(steps).toHaveTextContent('Test found problems')
    expect(steps).toHaveTextContent(/Fix, try 2/)
    expect(steps).toHaveTextContent('Test gave no result')
    expect(steps).toHaveTextContent(/Fix, try 3 · running/)
    expect(steps).not.toHaveTextContent('Test passed')
    expect(within(steps).getAllByRole('img', { name: 'failed' })).toHaveLength(1)
  })

  it('says what Glyph does right now, and opens it', async () => {
    answer([issue({ runs: [run({ id: 'live', live: true, ended: null, outcome: '' })] }), merged])
    show()
    const now = await screen.findByLabelText('Right now')
    expect(now).toHaveTextContent('#45')
    fireEvent.click(within(now).getByRole('button', { name: /Watch/ }))
    expect(open).toHaveBeenCalledWith('p1', 'live')
  })

  it('filters, and says so when nothing matches', async () => {
    answer([issue({}), merged, hunt])
    show()
    await screen.findByText(/Wrong number/)
    fireEvent.click(screen.getByRole('button', { name: 'Merged' }))
    expect(screen.queryByText(/The port is not changed/, { selector: '[data-desk-row] *' })).toBeNull()
    expect(screen.getByText(/Wrong number/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Needs you' }))
    expect(screen.getByText('Nothing waits for you')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Bug hunts' }))
    expect(screen.getByText(/src\/tools/)).toBeInTheDocument()
  })

  it('is as the person left it when they come back from a session', async () => {
    answer([issue({}), merged])
    const { unmount } = show()
    await screen.findByText(/Wrong number/)
    fireEvent.click(screen.getByRole('button', { name: 'Merged' }))
    fireEvent.click(row(/#44/))
    unmount()
    show()
    expect(await screen.findByRole('list', { name: '#44, step by step' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Merged' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('says why an issue waits for the person, and that a fix waits for the setup', async () => {
    answer([issue({ state: 'stopped', group: 'you', stopped_why: 'the PR could not be opened' }),
      issue({ number: 50, state: 'queued-fix', title: 'Lost edit' })])
    render(<DeskHistory projectId="p1" setup={{ o__r: 'running' }} />)
    await screen.findByText(/Lost edit/)
    expect(row(/#50/)).toHaveTextContent('fix queued — waits for the setup')
    fireEvent.click(row(/#45/))
    expect(screen.getByText(/the PR could not be opened/)).toBeInTheDocument()
  })

  it('fetches older work on request', async () => {
    answer([merged], { more: 12 })
    show()
    fireEvent.click(await screen.findByRole('button', { name: 'Show older (12)' }))
    await waitFor(() => expect(api.getDeskHistory).toHaveBeenLastCalledWith('p1', 200))
  })

  it('keeps the last answer and says so when Glyph stops answering', async () => {
    vi.useRealTimers()
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'], now: new Date('2027-01-01T12:00:00') })
    answer([merged])
    show()
    await screen.findByText(/Wrong number/)
    ;(api.getDeskHistory as any).mockRejectedValue(new Error('down'))
    await act(async () => { vi.advanceTimersByTime(20_000) })
    expect(await screen.findByText(/Glyph did not answer/)).toBeInTheDocument()
    expect(screen.getByText(/Wrong number/)).toBeInTheDocument()
  })
})
