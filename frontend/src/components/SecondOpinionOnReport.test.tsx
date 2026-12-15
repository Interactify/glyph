// @vitest-environment jsdom
/**
 * The second opinion lives on the report it checks. It used to appear AFTER the report as its own
 * sub-agent row plus a note starting "Second opinion (…):" — a "final" report, then a second voice
 * judging it underneath. Now: one line under the report, "checking…" while it runs, the verdict when
 * it is done, the review and its thread behind a click — live, and the same after a reload.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { api } from '../lib/api'
import { ConversationPane } from './ConversationPane'
import { useSessionState } from '../store/sessionState'
import { useParts } from '../store/parts'
import { useSessions } from '../store/sessions'
import { useDelegations } from '../store/delegations'
import { answerDigest } from '../lib/secondOpinion'
import { Bubble } from './ConversationPane'

const noop = () => {}
const renderPane = () => render(
  <ConversationPane sessionId="s1" projectId="p1" title="T" disabled={false} onSend={vi.fn()} onStop={noop}
                    onExport={noop} onEdit={noop} onRegenerate={noop} onBranch={noop} category="" onSetCategory={noop} />,
)
const feed = (e: any) => act(() => { useSessionState.getState().handleEvent({ ...e, session_id: 's1' }) })

const TITLE = 'Second opinion (same model, fresh context)'
const TEXT = `${TITLE}:\n\nAll five claims hold: src/m1.py:3 and src/m2.py:4 say what the plan says.\nVERDICT: holds`
const REPORT = 'Change src/m1.py:3, then src/m2.py:4.'

beforeEach(() => {
  vi.restoreAllMocks()
  Element.prototype.scrollIntoView = () => {}       // jsdom has none; the pane follows the bottom
  vi.spyOn(api, 'getParts').mockResolvedValue({ parts: [] })
  vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
  useParts.setState({ parts: [], selectedId: null, loading: false })
  useSessions.setState({ sessions: [], selectedId: null })
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {} } as any)
})

/** The line, and the conversation row it sits in. */
function line() {
  const el = document.querySelector('[data-second-opinion]') as HTMLElement | null
  return { el, row: el?.closest('[data-row]') as HTMLElement | null }
}

async function answered() {
  renderPane()
  await feed({ type: 'session_status', status: 'running' })
  await feed({ type: 'run_started', task: 'Plan it.' })
  await feed({ type: 'assistant_message_complete', content: REPORT })
  await feed({ type: 'run_finished' })
  await feed({ type: 'delegation_started', id: 'so1', employee: '', role: '', task: TITLE, parent_delegation_id: null,
               playbook: 'second-opinion', answer_digest: answerDigest(REPORT) })
  await feed({ type: 'run_started', task: 'review', delegation_id: 'so1' })
}

describe('the second opinion, on the report it checks', () => {
  it('reads "checking…" under the report while it runs, then the verdict; no row or note of its own', async () => {
    await answered()
    let { el, row } = line()
    expect(el?.textContent).toContain('Second opinion: checking…')
    expect(row?.textContent).toContain(REPORT)                         // under the report, in its row
    expect(document.querySelectorAll('[data-row]').length).toBe(1)     // and nothing else

    const review = { verdict: 'holds', label: 'same model, fresh context',
                     review: 'All five claims hold: src/m1.py:3 and src/m2.py:4 say what the plan says.', warning: '' }
    await feed({ type: 'run_finished', delegation_id: 'so1' })
    await feed({ type: 'delegation_complete', id: 'so1', ok: true, result: TEXT, status: 'done', review })
    await feed({ type: 'notice', message: TEXT, delegation_id: 'so1' })
    await feed({ type: 'session_status', status: 'done' });
    ({ el, row } = line())
    expect(el?.getAttribute('data-second-opinion')).toBe('pass')
    expect(el?.textContent).toContain('Second opinion: checked — the claims it tested hold')
    expect(el?.textContent).toContain('same model, fresh context')
    expect(row?.textContent).toContain(REPORT)
    expect(document.querySelectorAll('[data-row]').length).toBe(1)     // the note is folded too
    expect(screen.queryByText(/VERDICT/)).toBeNull()
    expect(screen.queryByText(/thinking…/)).toBeNull()                  // and nothing still "thinks"

    // the review behind a click, and its thread behind another — every action opens
    fireEvent.click(screen.getByRole('button', { name: /Second opinion: checked/ }))
    expect(screen.getByText(/All five claims hold/)).toBeTruthy()
    const thread = screen.getByRole('button', { name: new RegExp(TITLE.replace(/[()]/g, '\\$&')) })
    expect(thread.getAttribute('aria-expanded')).toBe('false')
    await act(async () => { fireEvent.click(thread) })
    expect(thread.getAttribute('aria-expanded')).toBe('true')
  })

  it('problems: says so as a warning, and the warning about its own citations is in plain sight', async () => {
    await answered()
    const warning = 'Checked 2 file references in this review: 1 could not be confirmed — src/ghost.py:12 (no such file in this project).'
    await feed({ type: 'delegation_complete', id: 'so1', ok: true, result: 'x', status: 'done',
                 review: { verdict: 'problems', label: 'same model, fresh context', review: 'Refuted.', warning } })
    const { el } = line()
    expect(el?.getAttribute('data-second-opinion')).toBe('warn')
    expect(el?.textContent).toContain('Second opinion: found problems — read its notes')
    expect(el?.querySelector('[data-second-opinion-warning]')?.textContent).toBe(warning)   // not folded away
    expect(screen.queryByText('Refuted.')).toBeNull()                                         // the review is
  })

  it('no verdict it could read: neutral, never a pass', async () => {
    await answered()
    await feed({ type: 'delegation_complete', id: 'so1', ok: true, result: 'x', status: 'done',
                 review: { verdict: '', label: 'same model, fresh context', review: 'Looks fine.', warning: '' } })
    expect(line().el?.getAttribute('data-second-opinion')).toBe('neutral')
    expect(line().el?.textContent).toContain('Second opinion: checked — read its notes')
  })

  it('failed: says it could not run, with the reason; its own note is not a second row', async () => {
    await answered()
    await feed({ type: 'delegation_complete', id: 'so1', ok: false, result: 'it took longer than 600 seconds', status: 'error' })
    await feed({ type: 'notice', message: 'The second opinion could not run: it took longer than 600 seconds', delegation_id: 'so1' })
    expect(line().el?.getAttribute('data-second-opinion')).toBe('fail')
    expect(line().el?.textContent).toContain('Second opinion: could not run — it took longer than 600 seconds')
    expect(document.querySelectorAll('[data-row]').length).toBe(1)
  })

  it('stopped: says it was stopped, with the reason', async () => {
    await answered()
    const why = 'The run was stopped before the second opinion finished.'
    await feed({ type: 'delegation_complete', id: 'so1', ok: false, result: why, status: 'stopped' })
    await feed({ type: 'notice', message: why, delegation_id: 'so1' })
    expect(line().el?.getAttribute('data-second-opinion')).toBe('stopped')
    expect(line().el?.textContent).toContain('Second opinion: stopped — the run was stopped before the second opinion finished.')
    expect(document.querySelectorAll('[data-row]').length).toBe(1)
  })

  it('reopened from the timeline — the row listed above the answer — it is on the same report', async () => {
    const review = { verdict: 'problems', label: 'model judge', review: 'Refuted.', warning: '', answer: answerDigest(REPORT) }
    act(() => {
      useSessionState.getState().rehydrate('s1', [
        { kind: 'message', id: 'u0', role: 'user', content: 'Earlier.' },
        { kind: 'message', id: 'a0', role: 'assistant', content: 'An earlier answer.' },
        { kind: 'message', id: 'u1', role: 'user', content: 'Plan it.' },
        { kind: 'delegation', id: 'so1', title: 'Second opinion (model judge)', playbook: 'second-opinion',
          status: 'done', result: 'x', review_json: JSON.stringify(review), ms: 4000 },
        { kind: 'message', id: 'a1', role: 'assistant', content: REPORT },
        { kind: 'message', id: 'n1', role: 'note', content: 'x', delegation_id: 'so1' },
      ] as any)
    })
    renderPane()
    const { el, row } = line()
    expect(el?.getAttribute('data-second-opinion')).toBe('warn')
    expect(row?.textContent).toContain(REPORT)
    expect(row?.textContent).not.toContain('An earlier answer.')
    expect(document.querySelectorAll('[data-row]').length).toBe(4)     // u0, a0, u1, a1
    expect(el?.textContent).toContain('model judge')
  })

  // A reviewed plan started from the clarify card ("Yes, start now"): no user row follows, and the
  // walk goes on to say more at the top level — a phase report, the coordinator's question.
  it('a plan started from the card keeps the verdict on the reviewed answer, live and after a reload', async () => {
    await answered()
    const review = { verdict: 'holds', label: 'same model, fresh context', review: 'Fine.', warning: '',
                     answer: answerDigest(REPORT) }
    await feed({ type: 'delegation_complete', id: 'so1', ok: true, result: 'x', status: 'done', review })
    await feed({ type: 'run_started', task: 'Execute the plan.' })
    await feed({ type: 'assistant_message_complete', content: 'Phase 1 of 3 is done: the queue moved.' })
    await feed({ type: 'assistant_message_complete', content: '❓ Which database should the export use?' })
    expect(line().row?.textContent).toContain(REPORT)
    expect(line().row?.textContent).not.toContain('Phase 1 of 3')
    expect(document.querySelectorAll('[data-second-opinion]').length).toBe(1)

    // the same rows, reopened — the review's row stored above everything the run wrote
    useSessionState.setState({ slices: {} })
    act(() => {
      useSessionState.getState().rehydrate('s1', [
        { kind: 'message', id: 'u1', role: 'user', content: 'Plan it.' },
        { kind: 'delegation', id: 'so1', title: TITLE, playbook: 'second-opinion', status: 'done', result: 'x',
          review_json: JSON.stringify(review) },
        { kind: 'message', id: 'a1', role: 'assistant', content: REPORT },
        { kind: 'message', id: 'n1', role: 'note', content: 'x', delegation_id: 'so1' },
        { kind: 'message', id: 'p1', role: 'assistant', content: 'Phase 1 of 3 is done: the queue moved.' },
        { kind: 'message', id: 'q1', role: 'assistant', content: '❓ Which database should the export use?' },
      ] as any)
    })
    expect(line().el?.getAttribute('data-second-opinion')).toBe('pass')
    expect(line().row?.textContent).toContain(REPORT)
    expect(line().row?.textContent).not.toContain('Which database')
  })

  it('two runs and a follow-up sent during the review, reopened: each verdict on its own answer', async () => {
    const OTHER = 'Change src/m1.py:3, then end in src/m5.py:20.'
    const r1 = { verdict: 'holds', label: 'l', review: 'Fine.', warning: '', answer: answerDigest(REPORT) }
    const r2 = { verdict: 'problems', label: 'l', review: 'Refuted.', warning: '', answer: answerDigest(OTHER) }
    act(() => {
      useSessionState.getState().rehydrate('s1', [
        { kind: 'message', id: 'u1', role: 'user', content: 'Plan it.' },
        { kind: 'message', id: 'u2', role: 'user', content: 'And one more thing.' },
        { kind: 'message', id: 'a1', role: 'assistant', content: REPORT },
        { kind: 'delegation', id: 'so1', title: TITLE, playbook: 'second-opinion', status: 'done', result: 'x', review_json: JSON.stringify(r1) },
        { kind: 'message', id: 'n1', role: 'note', content: 'x', delegation_id: 'so1' },
        { kind: 'message', id: 'a2', role: 'assistant', content: OTHER },
        { kind: 'delegation', id: 'so2', title: TITLE, playbook: 'second-opinion', status: 'done', result: 'y', review_json: JSON.stringify(r2) },
        { kind: 'message', id: 'n2', role: 'note', content: 'y', delegation_id: 'so2' },
      ] as any)
    })
    renderPane()
    const lines = [...document.querySelectorAll('[data-second-opinion]')] as HTMLElement[]
    expect(lines.map((l) => l.getAttribute('data-second-opinion'))).toEqual(['pass', 'warn'])
    expect(lines[0].closest('[data-row]')?.textContent).toContain(REPORT)
    expect(lines[1].closest('[data-row]')?.textContent).toContain(OTHER)
  })

  it('a review whose answer is not in the conversation is shown on its own, never on another answer', async () => {
    const review = { verdict: 'holds', label: 'l', review: 'Fine.', warning: '', answer: answerDigest('an answer that is gone') }
    act(() => {
      useSessionState.getState().rehydrate('s1', [
        { kind: 'message', id: 'u1', role: 'user', content: 'Plan it.' },
        { kind: 'message', id: 'a1', role: 'assistant', content: REPORT },
        { kind: 'delegation', id: 'so1', title: TITLE, playbook: 'second-opinion', status: 'done', result: 'x', review_json: JSON.stringify(review) },
      ] as any)
    })
    renderPane()
    const { el, row } = line()
    expect(el?.getAttribute('data-second-opinion')).toBe('pass')           // its full verdict
    expect(row?.textContent).not.toContain(REPORT)                          // on its own row
  })
})

describe("a sub-agent's report in its own thread", () => {
  const noop2 = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }
  const open = async (m: any) => {
    render(<Bubble {...noop2} m={m} sessionId="s1" />)
    await act(async () => { fireEvent.click(screen.getAllByRole('button')[0]) })
    await act(async () => { await new Promise((r) => setTimeout(r, 20)) })
  }

  it("another sub-agent's note that repeats its report does not hide the report", async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([{ kind: 'message', id: 'n', role: 'note', content: 'Found it.' }] as any)
    await open({ id: 'm', role: 'subagent', content: 'Research', refId: 'd1', playbook: 'research', status: 'done', summary: 'Found it.' })
    expect(screen.getAllByText('Found it.').length).toBe(2)            // its report, and the note
  })

  it("a second opinion's note IS its report: shown once", async () => {
    vi.spyOn(api, 'delegationEvents').mockResolvedValue([{ kind: 'message', id: 'n', role: 'note', content: 'Found it.' }] as any)
    await open({ id: 'm', role: 'subagent', content: TITLE, refId: 'so9', playbook: 'second-opinion', status: 'done', summary: 'Found it.',
                 review: { verdict: 'holds', label: 'l', review: 'The review, in plain words.', warning: '' } })
    // the line, opened, then its thread opened
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: new RegExp(TITLE.replace(/[()]/g, '\\$&')) })) })
    await act(async () => { await new Promise((r) => setTimeout(r, 20)) })
    expect(screen.getAllByText('Found it.').length).toBe(1)
  })
})
