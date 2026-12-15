import { describe, it, expect } from 'vitest'
import { PLAN_BOX, planBoxState } from './status'

describe('a cancelled task', () => {
  it('has a muted box of its own, whatever the run is doing', () => {
    expect(planBoxState('cancelled', { running: true, current: true })).toBe('cancelled')
    expect(PLAN_BOX.cancelled.label).toBe('cancelled')
    expect(PLAN_BOX.cancelled.cls).toContain('var(--faint)')
  })
})
