import { act } from '@testing-library/react'
import { flushAllBatchers } from '../lib/frameBatch'

/**
 * Let the next animation frame happen. Events off the socket are applied once per frame
 * (lib/frameBatch.ts); a test that feeds events and then looks at the store or the screen says, with
 * this, that a frame has passed. It runs exactly what the frame callback runs, inside act() — the
 * batcher is never made synchronous for tests, because that would be testing another product.
 */
export function flushFrames(): void {
  act(() => {
    flushAllBatchers()
  })
}
