import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { SpecCard } from './SpecCard'
import { useScope } from '../store/scope'

afterEach(() => {
  cleanup()
  useScope.setState({ spec: null, dimensions: [], ledger: { active: false, confirmed: false } })
})

describe('SpecCard', () => {
  it('renders nothing when no ProjectSpec is active', () => {
    const { container } = render(<SpecCard />)
    expect(container.innerHTML).toBe('')
  })

  it('shows goal, tech stack, items, and open topics while interviewing', () => {
    useScope.setState({
      spec: {
        active: true,
        confirmed: false,
        goal: 'Build a classic 2D Super Mario game',
        tech_stack: 'HTML5 Canvas + TypeScript',
        quality_bar: 'Tight NES jump physics',
        out_of_scope: ['Multiplayer'],
        open_topics: ['Audio'],
        items: [
          { id: 'S1', area: 'Gameplay', text: 'Mario run and jump', kind: 'feature', status: 'active' },
          { id: 'S2', area: 'Levels', text: '32 levels', kind: 'feature', status: 'active' },
        ],
      },
    })
    render(<SpecCard />)
    expect(screen.getByText('Project spec')).toBeTruthy()
    expect(screen.getByText(/2 items · 1 open/)).toBeTruthy()
    expect(screen.getByText('Build a classic 2D Super Mario game')).toBeTruthy()
    expect(screen.getByText('Mario run and jump')).toBeTruthy()
    expect(screen.getByText('Multiplayer')).toBeTruthy()
    expect(screen.getByText('Audio')).toBeTruthy()
  })

  it('auto-collapses when confirmed and expands on click', () => {
    useScope.setState({
      spec: {
        active: true,
        confirmed: true,
        goal: 'Confirmed goal',
        items: [{ id: 'S1', area: 'Core', text: 'Core feature', kind: 'feature', status: 'active' }],
      },
    })
    render(<SpecCard />)
    expect(screen.getByText(/confirmed/i)).toBeTruthy()
    expect(screen.queryByText('Confirmed goal')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /project spec/i }))
    expect(screen.getByText('Confirmed goal')).toBeTruthy()
  })
})
