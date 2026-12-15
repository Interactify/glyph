// @vitest-environment jsdom
/**
 * The screenshot gallery, on the way INTO a session.
 *
 * A session's screenshots are read once, by App's effect on [sessionId] (App.tsx:287). The
 * conversation clears them on its own effect (ConversationPane.tsx:245-248, deps
 * [sessionId, working_dir]) — which also runs when the pane MOUNTS. Mounting happens whenever
 * chat is entered from somewhere else: the project panel's session list (the normal way in),
 * Overview, Search, Settings. The session id has not changed at that moment, so App's read does
 * not run again: the clear lands after the data and nothing ever re-reads it.
 *
 * Measured in the running app (production build on a throwaway copy of the real database):
 *   - project panel -> session with 228 screenshots: no gallery card, 0 <img> (setScreenshots(228)
 *     logged at t+52.3s, clear() at t+54.5s from ConversationPane's mount effect)
 *   - chat -> another session with 38 screenshots: "Browser screenshots (38)", 38 <img>
 *   - that same session, Overview and back: card gone, store back to 0
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { api } from '../lib/api'
import { ConversationPane } from './ConversationPane'
import { useVerify } from '../store/verify'
import { useParts } from '../store/parts'
import { useSessions } from '../store/sessions'

const noop = () => {}

function renderPane() {
  return render(
    <ConversationPane
      sessionId="s1" projectId="p1" title="Test" disabled={false}
      onSend={noop} onStop={noop} onExport={noop}
      onEdit={noop} onRegenerate={noop} onBranch={noop}
      category="" onSetCategory={noop}
    />,
  )
}

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(api, 'getParts').mockResolvedValue({ parts: [] })
  useParts.setState({ parts: [], selectedId: null, loading: false })
  useSessions.setState({ sessions: [], selectedId: null })
})

describe('opening a session that already has its screenshots', () => {
  it('still shows the gallery when the conversation mounts', () => {
    // App read them while the project panel was still on screen — the session was selected there.
    useVerify.getState().setScreenshots('s1', [
      { src: '/api/sessions/s1/screenshots/call_a.png', caption: 'the boot scene' },
      { src: '/api/sessions/s1/screenshots/call_b.png', caption: 'after the fix' },
    ])

    renderPane()   // the click on the session lands in chat: the pane mounts here

    expect(screen.queryByText(/Browser screenshots \(2\)/)).toBeTruthy()
    expect(useVerify.getState().screenshots.length).toBe(2)
  })
})

describe('and it still belongs to one session', () => {
  it('a different session does not inherit the last one\'s gallery', () => {
    useVerify.getState().setScreenshots('s0', [
      { src: '/api/sessions/s0/screenshots/old.png', caption: 'another session' },
    ])
    renderPane()          // this pane is session s1
    expect(screen.queryByText(/Browser screenshots/)).toBeNull()
    expect(useVerify.getState().screenshots.length).toBe(0)
  })
})
