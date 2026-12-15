import { describe, it, expect } from 'vitest'
import { useConfirm, confirmAction } from './confirm'

describe('confirm store', () => {
  it('opens, then resolves true when confirmed', async () => {
    const p = confirmAction({ title: 'Sikker?' })
    expect(useConfirm.getState().open).toBe(true)
    useConfirm.getState().respond(true)
    expect(await p).toBe(true)
    expect(useConfirm.getState().open).toBe(false)
    expect(useConfirm.getState().opts).toBeNull()
  })

  it('resolves false when cancelled', async () => {
    const p = confirmAction({ title: 'Sikker?', danger: true })
    useConfirm.getState().respond(false)
    expect(await p).toBe(false)
  })

  it('settles a displaced confirmation as declined instead of leaving it hanging forever', async () => {
    // A second confirm() call while the first is still pending used to overwrite `resolve` in the
    // store outright — the first promise's resolver was lost and `await confirmAction(...)` for it
    // never settled: no error, no timeout, just silence. Both must now settle.
    const first = confirmAction({ title: 'First' })
    const second = confirmAction({ title: 'Second' })
    // The dialog now showing is the SECOND one — only it can still be answered.
    expect(useConfirm.getState().opts?.title).toBe('Second')
    useConfirm.getState().respond(true)
    expect(await first).toBe(false)     // displaced — declined, not hung
    expect(await second).toBe(true)     // answered normally
  })
})
