// @vitest-environment jsdom
/**
 * An approval card goes when the command that asked for it is gone.
 *
 * 2026-10-02: three `rm -rf /tmp/…` cards were raised by a verifier, and each call that asked was
 * ended under them. The server now says so (`prompt_withdrawn`, as it already did for a password);
 * only password cards listened for it, so the approval cards stayed, asking about commands that would
 * never run — answering one approved nothing.
 */
import { beforeEach, expect, it, vi } from 'vitest'

vi.mock('./api', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, name: string) => (name === 'screenshotUrl' ? () => '' : () => Promise.resolve([])),
  }),
}))

import { applyServerEvents } from './serverEvents'
import type { ServerEvent } from './events'
import { useApprovals } from '../store/approvals'
import { useSessions } from '../store/sessions'

const S = 'sess-verify'

beforeEach(() => {
  useApprovals.setState({ pending: [] })
  useSessions.setState({ selectedId: S } as never)
})

it('a withdrawn approval card is taken off the screen', () => {
  applyServerEvents([
    { type: 'approval_requested', id: 'a1', command: 'rm -rf /tmp/glyph-verify-baseline', session_id: S },
    { type: 'approval_requested', id: 'a2', command: 'rm -rf /tmp/p2check', session_id: S },
  ] as ServerEvent[])
  expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['a1', 'a2'])

  applyServerEvents([{ type: 'prompt_withdrawn', id: 'a1', session_id: S }] as ServerEvent[])
  expect(useApprovals.getState().pending.map((p) => p.id)).toEqual(['a2'])
})
