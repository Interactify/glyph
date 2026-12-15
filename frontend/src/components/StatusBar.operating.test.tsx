// @vitest-environment jsdom
// `● operating <App>` is shown only while a driver session for that app is live in this
// conversation: it comes and goes with computer_status, and a top-level run_finished clears it.
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { StatusBar } from './StatusBar'
import { useSessionState } from '../store/sessionState'

const SID = 's1'
const feed = (ev: any, sid = SID) => useSessionState.getState().handleEvent({ ...ev, session_id: sid })

beforeEach(() => useSessionState.setState({ slices: {} }))
afterEach(() => cleanup())

describe('the operating line', () => {
  it('shows the app the conversation operates', () => {
    feed({ type: 'computer_status', app: 'Calculator' })
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByTestId('operating').textContent).toBe('● operating Calculator')
  })

  it('is gone when the status is cleared', () => {
    feed({ type: 'computer_status', app: 'Calculator' })
    feed({ type: 'computer_status', app: '' })
    render(<StatusBar sessionId={SID} />)
    expect(screen.queryByTestId('operating')).toBeNull()
  })

  it('is gone when the run ends', () => {
    feed({ type: 'computer_status', app: 'Calculator' })
    feed({ type: 'run_finished' })
    render(<StatusBar sessionId={SID} />)
    expect(screen.queryByTestId('operating')).toBeNull()
  })

  it("stays when only a sub-agent's run ends", () => {
    feed({ type: 'computer_status', app: 'Calculator' })
    feed({ type: 'run_finished', delegation_id: 'd1' })
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByTestId('operating')).toBeTruthy()
  })

  it("is another conversation's only", () => {
    feed({ type: 'computer_status', app: 'Calculator' }, 'other')
    render(<StatusBar sessionId={SID} />)
    expect(screen.queryByTestId('operating')).toBeNull()
  })

  it('can be seeded from the server after a refresh', () => {
    useSessionState.getState().setOperating(SID, 'Notes')
    render(<StatusBar sessionId={SID} />)
    expect(screen.getByTestId('operating').textContent).toBe('● operating Notes')
  })
})
