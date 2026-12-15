// @vitest-environment jsdom
/**
 * The composer, with fewer buttons (redesign A2 Task 2).
 *
 * One bordered field — `›  Ask Glyph …  ( / for commands )` with `⏎ send · ⌘K` at its right. The
 * row of chips above it (think, approve all, plan mode, verify, deep research) is gone: each is a
 * `/` command and a ⌘K entry now, and while one is ON it is a small pill inside the field's top
 * edge — click it and it is off — so nothing that changes what a message does is ever hidden.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'

// Counts how often the pane itself renders: PlanCard is a direct child of the pane, rendered on
// every pass of it. Typing is the composer's business and must not re-render the conversation.
const renders = vi.hoisted(() => ({ planCard: 0, composer: 0 }))
vi.mock('./PlanCard', () => ({ PlanCard: () => { renders.planCard++; return null } }))
// The composer reads its choices once per render (and nothing else calls useChoices here), so
// counting the calls counts the composer's renders.
vi.mock('../store/composer', async (orig) => {
  const actual = await orig<typeof import('../store/composer')>()
  return { ...actual, useChoices: (id: string | null) => { renders.composer++; return actual.useChoices(id) } }
})

import { ConversationPane } from './ConversationPane'
import { api } from '../lib/api'
import { useComposer, COMPOSER_DEFAULTS, choicesOf } from '../store/composer'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
import { useSessions } from '../store/sessions'
import { useParts } from '../store/parts'
import { useProjects } from '../store/projects'
import { useSettings } from '../store/settings'
import { useKnowledge } from '../store/knowledge'
import { useApprovals } from '../store/approvals'

const noop = () => {}

/** Render the pane and let its mount-time reads (the project's parts) land inside act (final review M9). */
async function pane(onSend: (...a: unknown[]) => void = noop) {
  const r = render(
    <ConversationPane
      sessionId="s1" projectId="p1" title="T" disabled={false}
      onSend={onSend} onStop={noop} onExport={noop} onEdit={noop} onRegenerate={noop}
      onBranch={noop} category="" onSetCategory={noop}
    />,
  )
  await act(async () => { await new Promise((res) => setTimeout(res, 0)) })
  return r
}

const field = () => screen.getByRole('textbox', { name: /message to glyph/i }) as HTMLTextAreaElement
const type = (text: string) => fireEvent.change(field(), { target: { value: text } })
const key = (k: string) => fireEvent.keyDown(field(), { key: k })
const list = () => screen.queryByRole('listbox', { name: /commands/i })
const rows = () => within(list()!).getAllByRole('option')
const pill = (name: RegExp) => screen.queryByRole('button', { name })

beforeEach(() => {
  vi.restoreAllMocks()
  Element.prototype.scrollIntoView = () => {}
  vi.spyOn(api, 'getParts').mockResolvedValue({ parts: [] })
  useParts.setState({ parts: [], selectedId: null, loading: false })
  useSessions.setState({ sessions: [{ id: 's1', project_id: 'p1', title: 'T', status: 'idle', pinned: 0 }], selectedId: 's1' })
  useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE } } })
  useProjects.setState({ projects: [{ id: 'p1', name: 'P', role: '', reasoning_effort: '' }], selectedId: 'p1' })
  useSettings.setState((s) => ({ settings: { ...s.settings, reasoning_effort: '', verify_before_done: undefined } }))
  useKnowledge.setState({ skills: [] })
  useApprovals.setState({ pending: [] })
  useComposer.setState({ ...COMPOSER_DEFAULTS })
})

describe('one bordered field', () => {
  it('reads › Ask Glyph … ( / for commands ), with ⏎ send and ⌘K at its right', async () => {
    await pane()
    expect(field().placeholder).toMatch(/^Ask Glyph … \( \/ for commands \)$/)
    expect(screen.getByRole('button', { name: 'Send' }).textContent).toMatch(/⏎\s*send/)
    expect(screen.getByRole('button', { name: /command palette/i }).textContent).toMatch(/⌘K|Ctrl K/)
    expect(screen.getByTestId('composer-prompt').textContent).toBe('›')
  })

  it('keeps the paperclip, as an icon with a name', async () => {
    await pane()
    const clip = screen.getByRole('button', { name: /attach/i })
    expect(clip.textContent).toBe('')
    expect(clip.querySelector('svg')).not.toBeNull()
  })

  it('has no row of chips any more — with everything off, no toggle is on screen', async () => {
    await pane()
    for (const name of [/approve all/i, /plan mode/i, /^verify/i, /deep research/i, /^think/i]) {
      expect(screen.queryByRole('button', { name })).toBeNull()
    }
  })

  // Cleanup V1: an input inside a bordered wrapper drew its own focus ring on top of the wrapper's
  // :focus-within accent border — a double frame. The field carries the class that turns its own
  // ring off (index.css); the wrapper alone still marks focus, in the accent colour.
  it('the field carries no ring of its own; the wrapper alone draws the focus frame', async () => {
    await pane()
    const f = field()
    expect(f.className).toContain('g-no-ring')
    const wrapper = f.parentElement?.parentElement
    expect(wrapper?.className).toContain('focus-within:border-[var(--accent)]')
  })
})

describe('a toggle that is ON is a pill in the field — click it and it is off', () => {
  it('approve all: shown for the session, turned off through the same endpoint', async () => {
    const save = vi.spyOn(api, 'setAutoApprove').mockResolvedValue(undefined)
    useSessions.setState({ sessions: [{ id: 's1', project_id: 'p1', title: 'T', status: 'idle', pinned: 0, auto_approve: 1 }], selectedId: 's1' })
    await pane()
    fireEvent.click(pill(/turn off approve all/i)!)
    expect(save).toHaveBeenCalledWith('s1', false)
    // The session record is written once the server took it (final review I2), so the pill goes then.
    await act(async () => {})
    expect(pill(/turn off approve all/i)).toBeNull()
  })

  it('plan mode: shown for the session, turned off through the same endpoint', async () => {
    const save = vi.spyOn(api, 'setPlanMode').mockResolvedValue(undefined)
    useSessions.setState({ sessions: [{ id: 's1', project_id: 'p1', title: 'T', status: 'idle', pinned: 0, plan_mode: 1 }], selectedId: 's1' })
    await pane()
    fireEvent.click(pill(/turn off plan mode/i)!)
    expect(save).toHaveBeenCalledWith('s1', false)
    // The session record is written once the server took it (final review I2), so the pill goes then.
    await act(async () => {})
    expect(pill(/turn off plan mode/i)).toBeNull()
  })

  it('verify: appears when turned on, disappears on click', async () => {
    await pane()
    expect(pill(/turn off verify/i)).toBeNull()
    act(() => useComposer.getState().setVerify('s1', true))
    fireEvent.click(pill(/turn off verify/i)!)
    expect(choicesOf(useComposer.getState(), 's1').verify).toBe(false)
    expect(pill(/turn off verify/i)).toBeNull()
  })

  it('deep research: appears armed with its depth, disappears on click', async () => {
    await pane()
    act(() => useComposer.getState().setDeepResearch('s1', true))
    const depth = screen.getByRole('combobox', { name: /research depth/i }) as HTMLSelectElement
    fireEvent.change(depth, { target: { value: 'udtømmende' } })
    expect(choicesOf(useComposer.getState(), 's1').depth).toBe('udtømmende')
    fireEvent.click(pill(/turn off deep research/i)!)
    expect(choicesOf(useComposer.getState(), 's1').deepResearch).toBe(false)
    expect(screen.queryByRole('combobox', { name: /research depth/i })).toBeNull()
  })

  it('think: a chosen level is a pill; clicking it goes back to inheriting', async () => {
    await pane()
    act(() => useComposer.getState().setEffort('s1', 'high'))
    const p = pill(/turn off think/i)!
    expect(p.textContent).toMatch(/think · high/)
    fireEvent.click(p)
    expect(choicesOf(useComposer.getState(), 's1').effort).toBe('')
    expect(pill(/turn off think/i)).toBeNull()
  })

  it('the part picker is a compact pill in the same place, saving through the working-dir path', async () => {
    vi.spyOn(api, 'getParts').mockResolvedValue({ parts: [
      { id: 'a', name: 'api', root_dir: '/srv/api', repo_slug: null, kind: '', is_default: 0 },
      { id: 'b', name: 'render', root_dir: '/srv/render', repo_slug: null, kind: '', is_default: 0 },
    ] })
    const save = vi.spyOn(api, 'setSessionWorkingDir').mockResolvedValue('/srv/render')
    await pane()
    await screen.findByText('api')
    const picker = screen.getByLabelText(/session starts in/i)
    expect(screen.getByTestId('composer-pills').contains(picker)).toBe(true)
    fireEvent.change(picker, { target: { value: 'b' } })
    await waitFor(() => expect(save).toHaveBeenCalledWith('s1', '/srv/render'))
  })
})

describe('/ opens an inline completion list', () => {
  it('lists the commands on /, and closes on ordinary text', async () => {
    await pane()
    type('/')
    expect(rows().map((r) => r.textContent)).toEqual(expect.arrayContaining([
      expect.stringContaining('/think'), expect.stringContaining('/approve-all'),
      expect.stringContaining('/plan-mode'), expect.stringContaining('/verify'),
      expect.stringContaining('/research'),
    ]))
    type('hello')
    expect(list()).toBeNull()
  })

  it('moves with ↑↓ and takes the selection on Tab', async () => {
    await pane()
    type('/')
    expect(rows()[0].getAttribute('aria-selected')).toBe('true')
    key('ArrowDown')
    expect(rows()[1].getAttribute('aria-selected')).toBe('true')
    key('ArrowUp')
    key('ArrowUp')  // stops at the top
    expect(rows()[0].getAttribute('aria-selected')).toBe('true')
    key('ArrowDown')
    key('Tab')
    expect(field().value).toBe('/approve-all ')
  })

  it('takes the selection on Enter instead of sending', async () => {
    const onSend = vi.fn()
    await pane(onSend)
    type('/ver')
    key('Enter')
    expect(field().value).toBe('/verify ')
    expect(onSend).not.toHaveBeenCalled()
  })

  it('closes on Esc, and Enter then sends what is typed', async () => {
    const onSend = vi.fn()
    await pane(onSend)
    type('/verify o')
    expect(list()).not.toBeNull()
    key('Escape')
    expect(list()).toBeNull()
    type('/verify on')
    key('Enter')
    expect(onSend).toHaveBeenCalledWith('/verify on', '', false, 'grundig', false, undefined)
  })

  it('says, for /think, what a task inherits and from where', async () => {
    useProjects.setState({ projects: [{ id: 'p1', name: 'P', role: '', reasoning_effort: 'medium' }], selectedId: 'p1' })
    await pane()
    type('/think ')
    expect(within(list()!).getByText(/inherits medium from the project/i)).toBeTruthy()
  })

  it('tells assistive tech which row is selected', async () => {
    await pane()
    type('/')
    expect(field().getAttribute('aria-controls')).toBe(list()!.id)
    expect(field().getAttribute('aria-activedescendant')).toBe(rows()[0].id)
  })

  // Final review M11: a textbox's aria-activedescendant is not reliably spoken, and a textarea may not
  // take the combobox role — so the row the arrows land on is also said in a polite live region.
  it('says the selected row aloud, and follows the arrows', async () => {
    await pane()
    const said = screen.getByTestId('composer-list-said')
    expect(said.getAttribute('aria-live')).toBe('polite')
    expect(said.textContent).toBe('')                       // mounted before it has anything to say
    type('/')
    expect(said.textContent).toContain(`(1 of ${rows().length})`)
    key('ArrowDown')
    expect(said.textContent).toContain(`(2 of ${rows().length})`)
    key('Escape')
    expect(said.textContent).toBe('')
  })

  // Cleanup M11: the live region was re-announcing on every keystroke that merely narrowed the
  // list, even when the row it names never changed. Three keystrokes that all leave /think as the
  // top row must produce the one announcement the list's opening already gave.
  it('typing that keeps the same first item announces once, not per keystroke', async () => {
    await pane()
    const said = screen.getByTestId('composer-list-said')
    type('/')
    const opened = said.textContent
    expect(opened).toContain('/think')
    expect(opened).toContain('1 of')
    type('/t')                       // narrows to just /think — still the same top row
    expect(said.textContent).toBe(opened)
    type('/th')
    expect(said.textContent).toBe(opened)
  })

  // Cleanup M11: typing onto a DIFFERENT top row is debounced ~300ms rather than spoken at once —
  // a burst of keystrokes gets one announcement, landed after the pause, not one per letter.
  it('typing onto a different row is debounced ~300ms, not spoken immediately', async () => {
    await pane()   // real timers for mount's own settle() — fake timers only around the debounce
    vi.useFakeTimers()
    try {
      const said = screen.getByTestId('composer-list-said')
      type('/')
      const opened = said.textContent
      expect(opened).toContain('/think')
      type('/v')                     // narrows to /verify — a different top row
      expect(said.textContent).toBe(opened)          // not yet
      act(() => { vi.advanceTimersByTime(299) })
      expect(said.textContent).toBe(opened)           // still not — under the debounce window
      act(() => { vi.advanceTimersByTime(1) })
      expect(said.textContent).toContain('/verify')
    } finally {
      vi.useRealTimers()
    }
  })
})

// Final review M12: Glyph is used from a phone; the field's own controls keep a 44px target there.
describe('touch targets', () => {
  it('gives send, attach, ⌘K and Stop 44px on a phone, and their own size from md up', async () => {
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, running: true } } })
    await pane()
    for (const name of [/^send$/i, /attach files/i, /command palette/i, /stop/i]) {
      const b = screen.getByRole('button', { name })
      for (const c of ['min-h-[44px]', 'min-w-[44px]', 'md:min-h-0', 'md:min-w-0']) expect(b.className, String(name)).toContain(c)
    }
  })
})

describe('the send path is unchanged', () => {
  it('sends the text with what the toggles hold, then disarms deep research', async () => {
    const onSend = vi.fn()
    await pane(onSend)
    act(() => {
      useComposer.getState().setEffort('s1', 'low')
      useComposer.getState().setDeepResearch('s1', true)
      useComposer.getState().setVerify('s1', true)
    })
    type('why is the build slow?')
    key('Enter')
    expect(onSend).toHaveBeenCalledWith('why is the build slow?', 'low', true, 'grundig', true, undefined)
    expect(choicesOf(useComposer.getState(), 's1').deepResearch).toBe(false)
    expect(field().value).toBe('')
  })

  it('sends from the ⏎ send button as from Enter', async () => {
    const onSend = vi.fn()
    await pane(onSend)
    type('hej')
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(onSend).toHaveBeenCalledWith('hej', '', false, 'grundig', false, undefined)
  })

  // Final review M15: a slash command is not a message, so it does not use up the armed research.
  it('leaves deep research armed across a slash command, and disarms it on the message', async () => {
    const onSend = vi.fn()
    await pane(onSend)
    act(() => useComposer.getState().setDeepResearch('s1', true))
    type('/think high')
    key('Escape')                 // close the / list, so Enter sends
    key('Enter')
    expect(onSend).toHaveBeenLastCalledWith('/think high', '', true, 'grundig', false, undefined)
    expect(choicesOf(useComposer.getState(), 's1').deepResearch).toBe(true)
    type('what changed in the API?')
    key('Enter')
    expect(onSend).toHaveBeenLastCalledWith('what changed in the API?', '', true, 'grundig', false, undefined)
    expect(choicesOf(useComposer.getState(), 's1').deepResearch).toBe(false)
  })

  // Final review M10b: the pane re-renders on every streamed token; the composer's props do not change.
  it('a streamed token re-renders the conversation, not the composer', async () => {
    await pane()
    const before = renders.composer
    const pane0 = renders.planCard
    act(() => useSessionState.setState((st) => ({ slices: { ...st.slices, s1: { ...st.slices.s1, draft: 'token by token' } } })))
    expect(renders.planCard).toBeGreaterThan(pane0)      // the pane did render
    expect(renders.composer).toBe(before)
  })

  it('typing re-renders the composer, not the conversation', async () => {
    await pane()
    const before = renders.planCard
    type('/')
    type('/th')
    type('hello there')
    expect(renders.planCard).toBe(before)
  })
})

// What travels with a message belongs to the session on screen. The store is global, so a choice
// made in A must not ride along from B — while going back to A finds A's choices where they were
// (before the store, the pane was never remounted by a session switch and kept them).
describe('per session', () => {
  const settle = () => act(async () => { await new Promise((res) => setTimeout(res, 0)) })
  function paneFor(sessionId: string, onSend: (...a: unknown[]) => void = noop) {
    return (
      <ConversationPane
        sessionId={sessionId} projectId="p1" title="T" disabled={false}
        onSend={onSend} onStop={noop} onExport={noop} onEdit={noop} onRegenerate={noop}
        onBranch={noop} category="" onSetCategory={noop}
      />
    )
  }

  beforeEach(() => {
    useSessions.setState({ sessions: [
      { id: 'A', project_id: 'p1', title: 'A', status: 'idle', pinned: 0 },
      { id: 'B', project_id: 'p1', title: 'B', status: 'idle', pinned: 0 },
    ], selectedId: 'A' })
    useSessionState.setState({ slices: { A: { ...EMPTY_SLICE }, B: { ...EMPTY_SLICE } } })
  })

  it('a choice armed in A is not shown in B, and B sends none of it', async () => {
    const onSend = vi.fn()
    const { rerender } = render(paneFor('A', onSend))
    await settle()
    act(() => {
      useComposer.getState().setEffort('A', 'high')
      useComposer.getState().setDeepResearch('A', true)
      useComposer.getState().setDepth('A', 'udtømmende')
      useComposer.getState().setVerify('A', true)
    })
    expect(pill(/turn off deep research/i)).not.toBeNull()
    rerender(paneFor('B', onSend))
    for (const name of [/turn off think/i, /turn off deep research/i, /turn off verify/i]) {
      expect(pill(name)).toBeNull()
    }
    type('hello from B')
    key('Enter')
    expect(onSend).toHaveBeenCalledWith('hello from B', '', false, 'grundig', false, undefined)
  })

  it('going back to A finds A\'s choices where they were', async () => {
    const onSend = vi.fn()
    const { rerender } = render(paneFor('A', onSend))
    await settle()
    act(() => {
      useComposer.getState().setEffort('A', 'high')
      useComposer.getState().setDeepResearch('A', true)
      useComposer.getState().setVerify('A', true)
    })
    rerender(paneFor('B', onSend))
    rerender(paneFor('A', onSend))
    expect(pill(/turn off think/i)!.textContent).toMatch(/think · high/)
    expect(pill(/turn off deep research/i)).not.toBeNull()
    type('back in A')
    key('Enter')
    expect(onSend).toHaveBeenCalledWith('back in A', 'high', true, 'grundig', true, undefined)
    // and the one-shot is spent in A only
    expect(pill(/turn off deep research/i)).toBeNull()
  })
})
