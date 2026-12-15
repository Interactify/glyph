import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { useDelegations } from '../store/delegations'
import { watchThread } from './threadPoll'

beforeEach(() => { vi.useFakeTimers(); useDelegations.setState({ openEvents: {}, openError: {} } as any) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

describe('watchThread', () => {
  it('a view that opens after the reader gave up starts it again', () => {
    const open = vi.spyOn(useDelegations.getState(), 'open').mockResolvedValue(undefined as any)
    const stopA = watchThread('d1', false)
    vi.advanceTimersByTime(5000 * 30)          // no report: it gave up after about two minutes
    open.mockClear()
    const stopB = watchThread('d1', false)     // the drawer opens on it now
    expect(open).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(5000)
    expect(open).toHaveBeenCalledTimes(2)
    stopA(); stopB()
  })
})
