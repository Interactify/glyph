import { render, screen } from '@testing-library/react'
import { describe, it, expect, beforeEach } from 'vitest'
import { PlanCard } from './PlanCard'
import { useSessionState } from '../store/sessionState'

const withPlan = (plan: { text: string; status: string }[]) =>
  useSessionState.setState({ slices: { s1: { ...useSessionState.getState().slices.s1, plan } } } as any)

describe('PlanCard', () => {
  beforeEach(() => useSessionState.setState({ slices: {} } as any))

  it('says the plan stopped instead of showing a step still running', () => {
    // The complaint this exists for: a finished session whose card read "Step 1 of 7" with a play
    // icon, forever. The work had been done and delivered; only the card disagreed.
    withPlan([{ text: 'one', status: 'done' },
              { text: 'two', status: 'stopped' },
              { text: 'three', status: 'pending' }])
    render(<PlanCard sessionId="s1" />)
    expect(screen.getByText(/stopped at step 2 of 3/i)).toBeInTheDocument()
    expect(screen.queryByText(/^Step 2 of 3$/)).toBeNull()
  })

  it('still counts a running plan the way it always did', () => {
    withPlan([{ text: 'one', status: 'done' }, { text: 'two', status: 'active' }])
    render(<PlanCard sessionId="s1" />)
    expect(screen.getByText('Step 2 of 2')).toBeInTheDocument()
  })

  it('still says a finished plan is complete', () => {
    withPlan([{ text: 'one', status: 'done' }, { text: 'two', status: 'done' }])
    render(<PlanCard sessionId="s1" />)
    expect(screen.getByText('Checklist done')).toBeInTheDocument()
  })
})
