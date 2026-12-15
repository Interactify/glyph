import { describe, it, expect } from 'vitest'
import { canSubmitAnswer } from './clarifyAnswer'

describe('canSubmitAnswer', () => {
  it('rejects empty / whitespace-only answers', () => {
    expect(canSubmitAnswer('')).toBe(false)
    expect(canSubmitAnswer('   \n  ')).toBe(false)
  })
  it('accepts any non-empty answer, including multi-line', () => {
    expect(canSubmitAnswer('Mina Barber')).toBe(true)
    expect(canSubmitAnswer('1. Mina Barber\n2. Storgade 4')).toBe(true)
  })
})
