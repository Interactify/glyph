// @vitest-environment jsdom
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ScopeCard } from './ScopeCard'
import { useScope } from '../store/scope'
import type { ScopeDimension } from '../lib/scopeProgress'

const DIMS: ScopeDimension[] = [
  { key: 'purpose', label: 'Purpose', status: 'covered', value: 'a tool that plans work' },
  { key: 'users', label: 'Users', status: 'covered', value: 'one developer' },
  { key: 'platform', label: 'Platform', status: 'missing', value: '' },
]

describe('ScopeCard', () => {
  beforeEach(() => {
    useScope.setState({ dimensions: [], sessionId: null })
  })

  it('renders nothing until the scope has dimensions', () => {
    const { container } = render(<ScopeCard />)
    expect(container.firstChild).toBeNull()
  })

  it('shows the filled count against the total', () => {
    useScope.setState({ dimensions: DIMS, sessionId: 's1' })
    render(<ScopeCard />)
    expect(screen.getByText('2/3')).toBeTruthy()
  })

  // The Plan tab is an overflowing flex column. A flex item's automatic minimum size
  // (min-height: auto) only protects items that do NOT clip their overflow — this card
  // clips to keep its rounded corners, so its minimum resolves to 0 and the column
  // squeezes it to a ~2px sliver whenever a plan tree fills the panel. Pinning
  // flex-shrink: 0 is what keeps the card at its own height and lets the column scroll,
  // the same pairing PlanCockpit uses one sibling below.
  it('refuses to be flex-shrunk, since it clips its own overflow', () => {
    useScope.setState({ dimensions: DIMS, sessionId: 's1' })
    const { container } = render(<ScopeCard />)
    const root = container.firstElementChild as HTMLElement

    expect(root.className).toContain('overflow-hidden')
    expect(root.className).toContain('shrink-0')
  })
})
