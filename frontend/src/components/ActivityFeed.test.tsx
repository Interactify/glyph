import { render, screen } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import { ActivityFeed } from './ActivityFeed'

const line = (text: string, kind?: string) => ({ t: 1, text, kind })

describe('ActivityFeed', () => {
  it('renders a refused line in its own colour, not as progress', () => {
    // A diagnostic run has no permission gate: §1.2/§1.3 argue that the live feed is what makes one
    // unnecessary, so what the run was NOT allowed to do has to be legible here. A refusal coloured
    // like an ordinary progress line is the same silence in a different place.
    render(
      <ActivityFeed
        title="Diagnosing"
        live
        lines={[
          line('save_orientation {"claim":"build_dir"}'),
          line('backend: refused — evidence file could not be read: \'next.config.mjs\'', 'refused'),
        ]}
      />,
    )
    const progress = screen.getByText(/save_orientation/)
    const refusal = screen.getByText(/refused — evidence file could not be read/)
    expect(refusal).toHaveStyle({ color: 'var(--warn, var(--accent))' })
    expect(refusal.getAttribute('style')).not.toEqual(progress.getAttribute('style'))
  })

  it('still separates an error from a refusal', () => {
    render(<ActivityFeed title="Diagnosing" live={false} lines={[line('the run failed', 'error')]} />)
    expect(screen.getByText('the run failed')).toHaveStyle({ color: 'var(--danger, var(--accent))' })
  })
})
