/**
 * A run that failed says so in the reopened session too, not only in the open socket.
 *
 * 2026-10-02: a run whose model server could not be reached broadcast its `run_error` and recorded
 * nothing, so the session read `done` with no reply at all once the page was reloaded. The server now
 * records the run's own failure as an `error` row; the reopened session must show it as the same
 * error line the live event draws — and once, when the live line is still on screen.
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useSessionState, type Message } from './sessionState'
import type { TimelineItem } from '../lib/api'

const S = 'sess-unreachable'
const slice = () => useSessionState.getState().get(S)
const line = (m: Message) => `${m.role}:${m.content}`
const SAID = 'Could not reach the model server at http://llm-server.local:8080/v1: [Errno 8] nodename nor servname provided, or not known'

const TIMELINE: TimelineItem[] = [
  { kind: 'message', id: 'u1', seq: 1, role: 'user', content: 'Plan this', at: '2026-10-02 09:55:08' },
  { kind: 'message', id: 'e1', seq: 2, role: 'error', content: SAID, at: '2026-10-02 09:55:12' },
]

beforeEach(() => {
  useSessionState.setState({ slices: {} })
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-10-02T09:55:08Z'))   // the moment the person sent it
})
afterEach(() => { vi.useRealTimers() })

it('a reopened session shows the recorded failure as an error line', () => {
  useSessionState.getState().rehydrate(S, TIMELINE)
  expect(slice().messages.map(line)).toEqual(['user:Plan this', `error:${SAID}`])
})

it('the live error line and the recorded one are one line', () => {
  // The page stayed open through the run: the person's message and the failure are on screen live.
  useSessionState.getState().addUserMessage(S, 'Plan this')
  useSessionState.getState().handleEvents([{ type: 'run_error', message: SAID, session_id: S } as never])
  useSessionState.getState().rehydrate(S, TIMELINE)
  expect(slice().messages.map(line)).toEqual(['user:Plan this', `error:${SAID}`])
})
