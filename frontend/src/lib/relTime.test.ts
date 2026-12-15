import { describe, it, expect, vi, afterEach } from 'vitest'
import { relTime } from './relTime'

describe('relTime', () => {
  afterEach(() => vi.useRealTimers())
  it('formats seconds/minutes/hours/days and handles empty/invalid', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-06-16T12:00:00Z'))
    expect(relTime('2026-06-16 11:58:00')).toBe('2m')   // sqlite UTC "space" format
    expect(relTime('2026-06-16T09:00:00Z')).toBe('3t')  // ISO format
    expect(relTime('2026-06-13 12:00:00')).toBe('3d')
    expect(relTime('2026-06-16 11:59:30')).toBe('30s')
    expect(relTime('')).toBe('')
    expect(relTime(null)).toBe('')
    expect(relTime('not-a-date')).toBe('')
  })
})
