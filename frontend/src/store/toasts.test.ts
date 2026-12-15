import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useToasts } from './toasts'

beforeEach(() => useToasts.setState({ toasts: [] }))

describe('toasts', () => {
  it('defaults to info and carries an explicit type', () => {
    useToasts.getState().push('hej')
    expect(useToasts.getState().toasts[0].type).toBe('info')
    useToasts.getState().push('fejl', 'error')
    expect(useToasts.getState().toasts[1]).toMatchObject({ text: 'fejl', type: 'error' })
  })

  it('dismiss removes a toast by id', () => {
    useToasts.getState().push('a', 'success')
    const id = useToasts.getState().toasts[0].id
    useToasts.getState().dismiss(id)
    expect(useToasts.getState().toasts).toHaveLength(0)
  })

  describe('how long they stay', () => {
    beforeEach(() => vi.useFakeTimers())
    afterEach(() => vi.useRealTimers())

    // An error you cannot finish reading is an error you cannot act on. A refused merge said why,
    // for four and a half seconds, and then took the reason away with it — leaving "it doesn't
    // work" as the only thing that could be reported back.
    it('keeps an error on screen until it is dismissed', () => {
      useToasts.getState().push('merge failed: it conflicts with beta', 'error')
      vi.advanceTimersByTime(60_000)
      expect(useToasts.getState().toasts).toHaveLength(1)
      useToasts.getState().dismiss(useToasts.getState().toasts[0].id)
      expect(useToasts.getState().toasts).toHaveLength(0)
    })

    it('still clears the ones that only confirm something worked', () => {
      useToasts.getState().push('Merged', 'success')
      useToasts.getState().push('Scanning…', 'info')
      vi.advanceTimersByTime(5_000)
      expect(useToasts.getState().toasts).toHaveLength(0)
    })

    // A merge that lands but leaves something the person must act on (an unnamed stash) is the same
    // shape of problem as a failed merge — the warning must not fade before it can be read.
    it('keeps a warning on screen until it is dismissed, like an error', () => {
      useToasts.getState().push('could not restore your uncommitted changes — kept as stash@{0}', 'warning')
      vi.advanceTimersByTime(60_000)
      expect(useToasts.getState().toasts).toHaveLength(1)
      useToasts.getState().dismiss(useToasts.getState().toasts[0].id)
      expect(useToasts.getState().toasts).toHaveLength(0)
    })
  })
})
