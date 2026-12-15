import { describe, it, expect } from 'vitest'
import { fuzzyScore } from './fuzzy'

describe('fuzzyScore', () => {
  it('answers null when the letters are not all there, in order', () => {
    expect(fuzzyScore('zq', 'Settings')).toBeNull()
    expect(fuzzyScore('stg', 'Settings')).not.toBeNull()
    expect(fuzzyScore('tes', 'Settings')).toBeNull()
    expect(fuzzyScore('gs', 'sg')).toBeNull()
  })

  it('matches everything with a blank needle, at no score', () => {
    expect(fuzzyScore('', 'Anything')).toBe(0)
  })

  it('ignores case', () => {
    expect(fuzzyScore('DVNV', 'dev env')).toBe(fuzzyScore('dvnv', 'Dev env'))
  })

  it('reads a label typed without its vowels ("dvnv" → Dev env)', () => {
    expect(fuzzyScore('dvnv', 'Dev env')).not.toBeNull()
  })

  // The word-start bonus: the initials of a label are what a person types for it.
  it('scores the initials of the words above the same letters buried inside a word', () => {
    expect(fuzzyScore('pm', 'Plan mode: turn on')!).toBeGreaterThan(fuzzyScore('pm', 'Improvement')!)
  })

  it('counts a camelCase hump and a word after punctuation as word starts', () => {
    expect(fuzzyScore('sa', 'setAside')).toBe(fuzzyScore('sa', 'set aside'))
    expect(fuzzyScore('ta', 'Think: auto')).toBe(fuzzyScore('ta', 'Think auto'))
  })

  it('scores letters typed together above the same letters spread apart', () => {
    expect(fuzzyScore('cron', 'Cron jobs')!).toBeGreaterThan(fuzzyScore('cron', 'Conversations')!)
  })

  it('ranks the label that starts with what was typed first', () => {
    expect(fuzzyScore('set', 'Settings')!).toBeGreaterThan(fuzzyScore('set', 'Model settings')!)
  })

  // A greedy left-to-right scan takes the first "m" in "demo" and misses the word start of "mode".
  it('finds the best way to place the letters, not the first', () => {
    expect(fuzzyScore('dm', 'demo mode')).toBe(fuzzyScore('dm', 'dx mode'))
    expect(fuzzyScore('dm', 'demo mode')!).toBeGreaterThan(fuzzyScore('dm', 'demox')!)
  })
})
