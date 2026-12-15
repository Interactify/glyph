import { describe, it, expect, beforeEach } from 'vitest'
import { useAuth } from './auth'

describe('auth store', () => {
  beforeEach(() => useAuth.setState({ needsLogin: false }))
  it('requireLogin flips the flag', () => {
    useAuth.getState().requireLogin()
    expect(useAuth.getState().needsLogin).toBe(true)
  })
})
