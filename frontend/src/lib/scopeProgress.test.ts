import { describe, it, expect } from 'vitest'
import { scopeProgress, type ScopeDimension } from './scopeProgress'

const d = (status: string): ScopeDimension => ({ key: 'k', label: 'l', status, value: '' })

describe('scopeProgress', () => {
  it('counts covered, skipped, filled (covered+skipped), total', () => {
    const dims = [d('covered'), d('covered'), d('skipped'), d('missing')]
    expect(scopeProgress(dims)).toEqual({ covered: 2, skipped: 1, filled: 3, total: 4 })
  })
})
