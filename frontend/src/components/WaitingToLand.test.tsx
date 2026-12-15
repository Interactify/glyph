// @vitest-environment jsdom
// Parallel C3, final review Minor 4: a plan leaf that has FINISHED on its branch and waits its turn
// to land is not running — its line says it is waiting to land, live and after a reload.
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { useSessionState } from '../store/sessionState'
import { Bubble } from './ConversationPane'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }

beforeEach(() => { useSessionState.setState({ slices: {} }) })

describe('a finished leaf waiting to land', () => {
  it('reads "waiting to land", not running, live', () => {
    const SID = 'w1'
    const h = useSessionState.getState().handleEvent
    h({ type: 'delegation_started', id: 'd1', employee: '', role: '', task: 'Task a',
        parent_delegation_id: null, branch: 'glyph/sub/d1', session_id: SID } as any)
    h({ type: 'delegation_landing', id: 'd1', result: 'wrote ui/x', session_id: SID } as any)
    const m = useSessionState.getState().slices[SID]!.messages.find((x) => x.refId === 'd1')!
    expect(m.status).toBe('landing')
    expect(m.summary).toBe('wrote ui/x')
    render(<Bubble {...noop} sessionId={SID} m={m} />)
    expect(screen.getByText('waiting to land')).toBeTruthy()
    expect(screen.queryByText(/working/)).toBeNull()
    expect(screen.getByRole('img').getAttribute('aria-label')).toBe('waiting to land')
    // …and its landing ends it as any sub-agent ends
    h({ type: 'delegation_complete', id: 'd1', ok: true, status: 'done', result: 'Landed', session_id: SID } as any)
    expect(useSessionState.getState().slices[SID]!.messages.find((x) => x.refId === 'd1')!.status).toBe('done')
  })

  it('reads the same after a reload', () => {
    useSessionState.getState().rehydrate('w2', [{ kind: 'delegation', id: 'd2', task: 'Task b',
      status: 'landing', result: 'wrote api/y' } as any])
    const m = useSessionState.getState().slices['w2']!.messages.find((x) => x.refId === 'd2')!
    expect(m.status).toBe('landing')
  })

})
