// @vitest-environment jsdom
// The computer-use card: "Glyph wants to see and operate <App> — allow for this session?". A real
// prompt, answered through /api/approvals/{id} like every approval — never a canned message.
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ActionsSection } from './Actions'
import { InboxPanel } from './InboxPanel'
import { useApprovals, pendingFromEvent } from '../store/approvals'
import { usePasswords } from '../store/passwords'
import { useVerify } from '../store/verify'

const QUESTION = 'Glyph wants to see and operate Calculator — allow for this session?'
const CARD = { type: 'app_access_requested', id: 'c1', app: 'Calculator', bundle_id: 'com.apple.calculator', question: QUESTION }

let fetchMock: ReturnType<typeof vi.fn>
beforeEach(() => {
  fetchMock = vi.fn(async (url: unknown) => ({ ok: true, json: async () => (String(url).includes("notifications") ? { items: [], unread: 0 } : []) }))
  vi.stubGlobal('fetch', fetchMock as any)
  usePasswords.setState({ pending: [] })
  useApprovals.setState({ pending: [] })
  useVerify.setState({ escalations: [] })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const posted = () => fetchMock.mock.calls
  .filter(([url]) => String(url).includes('/api/approvals/'))
  .map(([url, init]) => [String(url).replace(/^.*\/api/, '/api'), JSON.parse((init as any).body)])

describe('the app card', () => {
  it('reads the event into a pending app card, and a command approval as before', () => {
    expect(pendingFromEvent(CARD)).toEqual({ id: 'c1', command: '', app: 'Calculator', question: QUESTION })
    expect(pendingFromEvent({ type: 'approval_requested', id: 'a1', command: 'rm -rf x' }))
      .toEqual({ id: 'a1', command: 'rm -rf x' })
    expect(pendingFromEvent({ type: 'clarify_requested', id: 'q' })).toBeNull()
  })

  it('shows the exact sentence, and Allow posts approved: true', async () => {
    useApprovals.getState().add(pendingFromEvent(CARD)!)
    render(<ActionsSection />)
    expect(screen.getByText(QUESTION)).toBeTruthy()
    expect(screen.queryByText(/Approve command\?/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Allow' }))
    await waitFor(() => expect(posted()).toEqual([['/api/approvals/c1', { approved: true }]]))
    expect(useApprovals.getState().pending).toEqual([])
  })

  it("Don't allow posts approved: false", async () => {
    useApprovals.getState().add(pendingFromEvent(CARD)!)
    render(<ActionsSection />)
    fireEvent.click(screen.getByRole('button', { name: "Don't allow" }))
    await waitFor(() => expect(posted()).toEqual([['/api/approvals/c1', { approved: false }]]))
  })

  it('leaves the command approval card as it was', () => {
    useApprovals.getState().add({ id: 'a1', command: 'rm -rf build' })
    render(<ActionsSection />)
    expect(screen.getByText(/Approve command\?/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Allow' })).toBeNull()
  })

  it('shows the same card in the inbox', async () => {
    useApprovals.getState().add(pendingFromEvent(CARD)!)
    render(<InboxPanel onOpenSession={() => {}} />)
    expect(screen.getByText(QUESTION)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Allow' }))
    await waitFor(() => expect(posted()).toEqual([['/api/approvals/c1', { approved: true }]]))
  })
})
