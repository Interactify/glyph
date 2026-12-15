// @vitest-environment jsdom
/**
 * Opening a sub-agent has to show what the main thread used to show.
 *
 * Moving a sub-agent's work behind a click was right. Rendering it as `tool — summary — ms` was
 * not: the conversation had an icon per tool, the ssh host a command ran on, the browser action,
 * the arguments and the full result behind an expander, thoughts as markdown, notices. All of that
 * still exists in `Bubble` — the drill-in just stopped using it and printed a bare list instead.
 * "Man kunne se tankerne — kommentarene, output fra shell commands osv."
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { useSessionState } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import { api } from '../lib/api'
import { Bubble } from './ConversationPane'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

const THREAD = [
  { kind: 'tool', id: 't1', session_id: 's1', tool: 'shell', ok: 1, ms: 1240,
    args_json: '{"command":"ssh builder@10.0.0.4 npm test"}',
    result_json: '{"stdout":"12 passed, 0 failed","exit":0}',
    summary: '12 passed', at: '2026-09-13 10:00:01' },
  { kind: 'message', id: 'm1', session_id: 's1', role: 'thought',
    content: 'Testene er grønne, så jeg går videre til scenen.', at: '2026-09-13 10:00:04' },
  { kind: 'tool', id: 't2', session_id: 's1', tool: 'browser', ok: 1, ms: 800,
    args_json: '{"action":"screenshot","url":"http://localhost:5173"}',
    result_json: '{"url":"http://localhost:5173"}', has_screenshot: 1,
    summary: 'forsiden', at: '2026-09-13 10:00:09' },
  { kind: 'message', id: 'm2', session_id: 's1', role: 'note',
    content: '⚠ Konteksten er ved at være fuld', at: '2026-09-13 10:00:12' },
  { kind: 'message', id: 'm3', session_id: 's1', role: 'assistant',
    content: 'Scenen er bygget og testet.', reasoning: 'Først tjekkede jeg filen',
    at: '2026-09-13 10:00:20' },
]

beforeEach(() => {
  vi.restoreAllMocks()
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {}, openError: {} } as any)
  vi.spyOn(api, 'delegationEvents').mockResolvedValue(THREAD as any)
})

async function openIt() {
  render(<Bubble {...noop} sessionId="s1"
                 m={{ id: '1', role: 'subagent', content: 'Byg scenen', refId: 'd1',
                      ms: 94000, status: 'done' } as any} />)
  await act(async () => { screen.getAllByRole('button')[0].click() })
  await act(async () => { await useDelegations.getState().open('d1') })
}

describe('what an opened sub-agent shows', () => {
  // Redesign A2: a step leads with the glyph of how it ended (the Terminal Night artboard's ✓), where
  // it led with a per-tool icon; the tool is named beside it.
  it('names each tool, with the glyph of how it ended', async () => {
    await openIt()
    for (const tool of ['shell', 'browser']) {
      const row = screen.getByText(tool).closest('button')!
      expect(row.querySelector('[data-status-glyph]')!.textContent).toBe('✓')
    }
  })

  it('shows the thoughts', async () => {
    await openIt()
    expect(screen.getByText(/Testene er grønne/)).toBeTruthy()
  })

  it('shows a notice it raised', async () => {
    await openIt()
    expect(screen.getByText(/Konteksten er ved at være fuld/)).toBeTruthy()
  })

  it('gives up the shell output when you ask for it', async () => {
    await openIt()
    expect(screen.queryByText(/12 passed, 0 failed/)).toBeNull()   // not shouting by default
    await act(async () => { fireEvent.click(screen.getByText('shell')) })
    expect(screen.getByText(/12 passed, 0 failed/)).toBeTruthy()
    expect(screen.getByText(/ssh builder@10\.0\.0\.4 npm test/)).toBeTruthy()
  })

  it('says which machine a command ran on', async () => {
    await openIt()
    expect(screen.getByText(/10\.0\.0\.4/)).toBeTruthy()
  })

  it('still offers the screenshot it took', async () => {
    await openIt()
    const link = screen.getByText('view screenshot')
    expect(link.getAttribute('href')).toContain('/api/sessions/s1/screenshots/t2.png')
  })

  it('shows the report and the reasoning behind it', async () => {
    await openIt()
    expect(screen.getByText(/Scenen er bygget og testet/)).toBeTruthy()
    expect(screen.getByText(/Først tjekkede jeg filen/)).toBeTruthy()
  })
})
