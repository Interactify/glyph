// @vitest-environment jsdom
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { EmptyState } from './EmptyState'

describe('EmptyState', () => {
  it('renders title, hint and an action', () => {
    render(
      <EmptyState
        title="Nothing here yet"
        hint="Try something else"
        action={<button>Do something</button>}
      />,
    )
    expect(screen.getByText('Nothing here yet')).toBeTruthy()
    expect(screen.getByText('Try something else')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Do something' })).toBeTruthy()
  })
})
