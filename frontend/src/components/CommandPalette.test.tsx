import { render, screen, fireEvent, act, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { CommandPalette, openCommandPalette } from './CommandPalette'
import { ConfirmDialog } from './ConfirmDialog'
import { confirmAction, useConfirm } from '../store/confirm'
import type { Command, PaletteAction } from '../lib/commands'
import { PALETTE_RECENT_KEY } from '../lib/paletteRecent'
vi.mock('../lib/api')

// Choosing an entry is remembered ("the last used first"). Every test starts with nothing
// remembered, so the default order is what it sees unless it chose something itself.
beforeEach(() => { localStorage.removeItem(PALETTE_RECENT_KEY) })

// A small, fixed list: these tests are about the palette's behaviour, not about which destinations
// exist (that is commands.test.ts). Two entries share the word "board" so "the SELECTED one" and
// "the first one" can be told apart.
//
// Deliberately written in the WRONG order — Settings, Project, Session — while every test below still
// expects Plan first (Session), Improve second (the project), Settings last. Nothing preserves the
// source order; the sections do, and an implementation that renders `commands` as it received them
// fails on the first arrow-key test rather than on one carefully-worded one.
const COMMANDS: Command[] = [
  { id: 'settings', label: 'Settings', group: 'Settings', icon: 'settings',
    keywords: ['model'], target: { view: 'settings' } },
  { id: 'improve', label: 'Improve', group: 'Project', icon: 'refresh',
    keywords: ['board', 'fix'], target: { view: 'project', projectTab: 'parts' } },  // a fake row; any real tab
  { id: 'plan', label: 'Plan', group: 'Session', icon: 'list',
    keywords: ['board', 'blueprint'], target: { view: 'chat', sessionTab: 'plan' } },
]

function setup(ctx: { projectName?: string | null; hasSession?: boolean } = {}) {
  const onRun = vi.fn()
  const utils = render(
    <div>
      <textarea aria-label="Describe a task" />
      <CommandPalette
        commands={COMMANDS}
        projectName={ctx.projectName === undefined ? 'Acme' : ctx.projectName}
        hasSession={ctx.hasSession ?? true}
        onRun={onRun}
      />
    </div>,
  )
  return { onRun, composer: screen.getByLabelText('Describe a task'), ...utils }
}

const palette = () => screen.queryByRole('dialog', { name: /command palette/i })
const input = () => screen.getByRole('combobox')
const options = () => screen.getAllByRole('option')
const selected = () => options().find((o) => o.getAttribute('aria-selected') === 'true')

describe('CommandPalette', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
  })

  it('opens when asked by the top bar\'s button, clean, and a second ask closes it', () => {
    setup()
    act(() => openCommandPalette())
    expect(palette()).toBeInTheDocument()
    expect(input()).toHaveValue('')
    act(() => openCommandPalette())
    expect(palette()).toBeNull()
  })

  it('is not on screen until it is asked for', () => {
    setup()
    expect(palette()).toBeNull()
  })

  // Cleanup V1: the search field drew its own focus ring on top of the row's :focus-within accent
  // border — a double frame. The field carries the class that turns its own ring off (index.css);
  // the row around it alone still marks focus, in the accent colour.
  it('the search field carries no ring of its own; the row around it draws the focus frame', () => {
    setup()
    act(() => openCommandPalette())
    const field = input()
    expect(field.className).toContain('g-no-ring')
    expect(field.parentElement?.className).toContain('focus-within:border-[var(--accent)]')
  })

  // The composer takes the whole keyboard. If the palette listened on its own node it would never
  // see this, and the one place people are when they want to jump somewhere else is mid-sentence.
  it('opens on Cmd+K even while a text field has the keyboard', () => {
    const { composer } = setup()
    composer.focus()
    fireEvent.keyDown(composer, { key: 'k', metaKey: true })
    expect(palette()).toBeInTheDocument()
  })

  it('opens on Ctrl+K, for the machines without a Cmd key', () => {
    const { composer } = setup()
    fireEvent.keyDown(composer, { key: 'k', ctrlKey: true })
    expect(palette()).toBeInTheDocument()
  })

  // The failure that would make the app unusable: a global listener that swallows a letter. Typing
  // "k" in a message is not a request to navigate.
  it('does not open when a modifier-less key is typed into a field', () => {
    const { composer } = setup()
    composer.focus()
    fireEvent.keyDown(composer, { key: 'k' })
    fireEvent.change(composer, { target: { value: 'k' } })
    expect(palette()).toBeNull()
    expect((composer as HTMLTextAreaElement).value).toBe('k')
  })

  it('does not open on a bare k anywhere else either', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k' })
    expect(palette()).toBeNull()
  })

  it('filters to what was typed and drops what does not match', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'board' } })
    const shown = options().map((o) => o.textContent)
    expect(shown.some((t) => t?.includes('Improve'))).toBe(true)
    expect(shown.some((t) => t?.includes('Plan'))).toBe(true)
    expect(shown.some((t) => t?.includes('Settings'))).toBe(false)
  })

  it('goes where the top match points when Enter is pressed', () => {
    const { onRun } = setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'model' } })
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(onRun).toHaveBeenCalledTimes(1)
    expect(onRun.mock.calls[0][0].target).toEqual({ view: 'settings' })
  })

  // Arrowing down and pressing Enter must go to the row the person is looking at. An Enter wired to
  // results[0] passes every single-match test and fails a person every time they move.
  it('goes to the SELECTED row, not the first one', () => {
    const { onRun } = setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'board' } })
    fireEvent.keyDown(input(), { key: 'ArrowDown' })
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(onRun.mock.calls[0][0].target).toEqual({ view: 'project', projectTab: 'parts' })
  })

  it('keeps the moving selection visible and announced', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(selected()).toHaveTextContent('Plan')
    fireEvent.keyDown(input(), { key: 'ArrowDown' })
    expect(selected()).toHaveTextContent('Improve')
    expect(input()).toHaveAttribute('aria-activedescendant', selected()!.id)
    expect(selected()!.scrollIntoView).toHaveBeenCalled()
  })

  it('stops at the ends instead of wrapping past them', () => {
    const { onRun } = setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.keyDown(input(), { key: 'ArrowUp' })
    expect(selected()).toHaveTextContent('Plan')
    for (let i = 0; i < 5; i++) fireEvent.keyDown(input(), { key: 'ArrowDown' })
    expect(selected()).toHaveTextContent('Settings')
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(onRun.mock.calls[0][0].target).toEqual({ view: 'settings' })
  })

  // Typing after arrowing re-orders the list under the selection. Left where it was, Enter fires
  // whatever happens to sit at that index — a different destination than the one on screen.
  it('puts the selection back on top when the query changes', () => {
    const { onRun } = setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.keyDown(input(), { key: 'ArrowDown' })
    fireEvent.keyDown(input(), { key: 'ArrowDown' })
    fireEvent.change(input(), { target: { value: 'board' } })
    expect(selected()).toHaveTextContent('Plan')
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(onRun.mock.calls[0][0].id).toBe('plan')
  })

  it('closes on Escape without going anywhere', () => {
    const { onRun } = setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.keyDown(input(), { key: 'Escape' })
    expect(palette()).toBeNull()
    expect(onRun).not.toHaveBeenCalled()
  })

  it('closes once a destination is chosen, and opens clean next time', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'model' } })
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(palette()).toBeNull()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(input()).toHaveValue('')
    expect(options()).toHaveLength(COMMANDS.length)
  })

  it('can also be used with the mouse', () => {
    const { onRun } = setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.click(screen.getByRole('option', { name: /settings/i }))
    expect(onRun.mock.calls[0][0].id).toBe('settings')
    expect(palette()).toBeNull()
  })

  // Arrowing must not restart at each header. The fixture spans three sections with one row each,
  // so every single press here crosses a boundary — under a per-section index this stops at Plan.
  it('moves through the whole visible list, straight across the section boundaries', () => {
    const { onRun } = setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(selected()).toHaveTextContent('Plan')
    fireEvent.keyDown(input(), { key: 'ArrowDown' })
    expect(selected()).toHaveTextContent('Improve')
    fireEvent.keyDown(input(), { key: 'ArrowDown' })
    expect(selected()).toHaveTextContent('Settings')
    fireEvent.keyDown(input(), { key: 'ArrowUp' })
    expect(selected()).toHaveTextContent('Improve')
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(onRun.mock.calls[0][0].id).toBe('improve')
  })

  it('says so when nothing matches, rather than showing an empty box', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'zzzqqq' } })
    expect(screen.queryAllByRole('option')).toHaveLength(0)
    expect(screen.getByText(/no match/i)).toBeInTheDocument()
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(palette()).toBeInTheDocument()
  })
})

// The product owner's complaint: project-scoped destinations and app-wide ones sat in one list with
// a group word printed beside each row. The ownership belongs in a header, and the project's header
// is the project's NAME — which is what tells the system "Overview" from the project's "Overview".
describe('CommandPalette sections', () => {
  beforeEach(() => {
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
  })

  const sectionNames = () => screen.getAllByRole('group').map((g) => g.getAttribute('aria-label'))

  it('heads the project’s destinations with the project’s own name', () => {
    setup({ projectName: 'Acme' })
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(sectionNames()).toEqual(['Session', 'Acme', 'Settings'])
    // A header is a label, not somewhere to go: it must not be arrowed onto or Enter-able.
    expect(screen.queryByRole('option', { name: 'Acme' })).toBeNull()
  })

  it('no longer prints the group beside every row', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(screen.getByRole('option', { name: /improve/i })).toHaveTextContent(/^Improve$/)
  })

  // Not greyed, not empty — gone. Those rows point at a panel with no project behind them.
  it('drops the project section, and its destinations, when no project is selected', () => {
    const { onRun } = setup({ projectName: null })
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(sectionNames()).toEqual(['Session', 'Settings'])
    expect(screen.queryByRole('option', { name: /improve/i })).toBeNull()
    fireEvent.change(input(), { target: { value: 'fix' } })
    expect(screen.getByText(/no match/i)).toBeInTheDocument()
    expect(onRun).not.toHaveBeenCalled()
  })

  it('drops the session section when no session is open', () => {
    setup({ hasSession: false })
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(sectionNames()).toEqual(['Acme', 'Settings'])
    expect(screen.queryByRole('option', { name: /^plan$/i })).toBeNull()
  })

  // The fixture is ordered Settings, Project, Session. Anything that renders the array as given puts
  // Settings on top.
  it('puts what is open first — the session, then its project — whatever order the list arrived in', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(options().map((o) => o.textContent)).toEqual(['Plan', 'Improve', 'Settings'])
  })

  // The trap: the grouping must not turn into a filter. Each of these lives in a different section
  // and each has to be findable by a word that is not in its label.
  it('filters across every section, not just the first one', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    for (const [typed, expected] of [['fix', 'Improve'], ['blueprint', 'Plan'], ['model', 'Settings']]) {
      fireEvent.change(input(), { target: { value: typed } })
      expect(options().map((o) => o.textContent), `typed "${typed}"`).toEqual([expected])
    }
  })

  it('takes its headers away with the rows they belonged to', () => {
    setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'model' } })
    expect(sectionNames()).toEqual(['Settings'])
    expect(screen.queryByText('Acme')).toBeNull()
  })

  // Enter after filtering must still land on the row on screen, even though the sections above it
  // vanished as the query narrowed.
  it('still opens the selected row after the sections above it have gone', () => {
    const { onRun } = setup()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    fireEvent.change(input(), { target: { value: 'board' } })
    expect(options().map((o) => o.textContent)).toEqual(['Plan', 'Improve'])
    fireEvent.keyDown(input(), { key: 'ArrowDown' })
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(onRun.mock.calls[0][0].id).toBe('improve')
  })
})

// A confirmation dialog is the one thing on screen that a stray keystroke can destroy something
// with: it listens on `window` for Enter ("yes") and Escape ("no") for as long as it is open. The
// palette sits above it at z-[70], and React runs its handlers on the app's root container — so a
// key the palette had already acted on went on bubbling to that window listener afterwards. Someone
// answering "discard these changes?" who reached for ⌘K instead would confirm the discard without
// ever seeing it.
describe('CommandPalette and a confirmation dialog', () => {
  beforeEach(() => {
    useConfirm.setState({ open: false, opts: null, resolve: null, checked: false })
  })

  /** Let the confirmation's promise actually settle. Its answer arrives two microtasks after
   *  `respond`, so a single `await` reports "never answered" even when it just was — an assertion
   *  that cannot fail is worse than no assertion. */
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })

  /** Mount both, open the palette, and THEN raise a confirmation under it. */
  function overADialog() {
    const onRun = vi.fn()
    const answered = vi.fn()
    render(
      <div>
        <CommandPalette commands={COMMANDS} onRun={onRun} />
        <ConfirmDialog />
      </div>,
    )
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    act(() => { void confirmAction({ title: 'Discard these changes?', danger: true }).then(answered) })
    return { onRun, answered }
  }

  it('does not confirm the dialog underneath with the Enter that chose a destination', async () => {
    const { onRun, answered } = overADialog()
    fireEvent.change(input(), { target: { value: 'model' } })
    fireEvent.keyDown(input(), { key: 'Enter' })

    expect(onRun).toHaveBeenCalledTimes(1)          // the palette did its own job
    await settle()
    expect(answered).not.toHaveBeenCalled()         // ...and answered nothing on the way past
    expect(useConfirm.getState().open).toBe(true)
    expect(screen.getByText('Discard these changes?')).toBeInTheDocument()
  })

  // Escape is the same leak with the opposite outcome — the question is silently declined and the
  // action the person asked for never happens. Cheaper than a discard, and just as invisible.
  it('does not decline the dialog underneath with the Escape that closed it', async () => {
    const { answered } = overADialog()
    fireEvent.keyDown(input(), { key: 'Escape' })

    expect(palette()).toBeNull()
    await settle()
    expect(answered).not.toHaveBeenCalled()
    expect(useConfirm.getState().open).toBe(true)
  })

  // Deliberate: ⌘K does not open over a pending question. The dialog is the app BLOCKING on an
  // answer — a promise is suspended behind it — and the palette would cover the very sentence being
  // agreed to. Decline it (Escape, or Cancel) and ⌘K works again immediately.
  it('does not open over a pending confirmation at all', async () => {
    const answered = vi.fn()
    render(
      <div>
        <CommandPalette commands={COMMANDS} onRun={vi.fn()} />
        <ConfirmDialog />
      </div>,
    )
    act(() => { void confirmAction({ title: 'Discard these changes?', danger: true }).then(answered) })
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })

    expect(palette()).toBeNull()
    await settle()
    expect(answered).not.toHaveBeenCalled()
    expect(screen.getByText('Discard these changes?')).toBeInTheDocument()
  })

  // The top bar's ⌘K button is the same door as the chord, with the same lock on it.
  it('does not open from the ⌘K button over a pending confirmation either', () => {
    render(
      <div>
        <CommandPalette commands={COMMANDS} onRun={vi.fn()} />
        <ConfirmDialog />
      </div>,
    )
    act(() => { void confirmAction({ title: 'Discard these changes?' }) })
    act(() => openCommandPalette())
    expect(palette()).toBeNull()
  })

  it('opens again the moment the question has been answered', async () => {
    const answered = vi.fn()
    render(
      <div>
        <CommandPalette commands={COMMANDS} onRun={vi.fn()} />
        <ConfirmDialog />
      </div>,
    )
    act(() => { void confirmAction({ title: 'Discard these changes?' }).then(answered) })
    fireEvent.click(screen.getByRole('button', { name: /annullér/i }))
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(palette()).toBeInTheDocument()
  })

  // The containment itself, stated without the dialog: a global shortcut belonging to some other
  // part of the app must not fire because someone was typing in the palette. ConfirmDialog is the
  // one that made this expensive, but it is not the only listener on `window` and it will not be
  // the last — the two tests above pass on EITHER lock (this one, or the dialog ignoring a keystroke
  // another handler claimed), and this is what proves this lock is really there.
  it('lets no keystroke out to a global shortcut while it is open', () => {
    const global = vi.fn()
    window.addEventListener('keydown', global)
    try {
      render(<CommandPalette commands={COMMANDS} onRun={vi.fn()} />)
      for (const key of ['a', 'ArrowDown', 'ArrowUp', 'Enter', 'Escape', 'Tab', 'Delete']) {
        // Enter and Escape close the palette, so each key gets it freshly open. The chord that
        // opens it is the one keystroke that IS the window's, hence the clear straight after.
        if (!palette()) fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
        global.mockClear()
        const field = input()
        fireEvent.keyDown(field, { key })
        if (palette()) fireEvent.keyUp(field, { key })   // still mounted: the release bubbles too
        expect(global, `${key} escaped the palette`).not.toHaveBeenCalled()
      }
    } finally {
      window.removeEventListener('keydown', global)
    }
  })

  // The palette is still closable by the chord that opened it — which it now has to do itself,
  // since the window listener that used to do it can no longer see the keystroke.
  it('still closes on a second Cmd+K', () => {
    render(<CommandPalette commands={COMMANDS} onRun={vi.fn()} />)
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(palette()).toBeInTheDocument()
    fireEvent.keyDown(input(), { key: 'k', metaKey: true })
    expect(palette()).toBeNull()
  })
})

// Things the palette DOES, beside the places it goes (redesign A2 Task 0): a control that leaves
// the screen stays reachable here, with its keyboard shortcut shown.
describe('CommandPalette actions', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
  })

  function withActions(actions: PaletteAction[]) {
    const onRun = vi.fn()
    render(<CommandPalette commands={COMMANDS} projectName="Acme" hasSession onRun={onRun}
      actions={actions} />)
    act(() => openCommandPalette())
    return onRun
  }
  const toggleRail = (run = vi.fn()): PaletteAction => ({
    id: 'toggle-rail', label: 'Toggle activity rail', group: 'Toggles', icon: 'activity',
    keywords: ['sidebar'], shortcut: '⌘.', run,
  })

  it('lists each in its group, Toggles before Settings', () => {
    withActions([toggleRail()])
    const groups = screen.getAllByRole('group').map((g) => g.getAttribute('aria-label'))
    expect(groups).toEqual(['Session', 'Acme', 'Toggles', 'Settings'])
  })

  it('shows the shortcut beside the action', () => {
    withActions([toggleRail()])
    const row = screen.getByRole('option', { name: /toggle activity rail/i })
    expect(row.textContent).toContain('⌘.')
  })

  it('runs the action instead of navigating, and closes', () => {
    const run = vi.fn()
    const onRun = withActions([toggleRail(run)])
    fireEvent.change(input(), { target: { value: 'toggle activity' } })
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(run).toHaveBeenCalledTimes(1)
    expect(onRun).not.toHaveBeenCalled()
    expect(palette()).toBeNull()
  })

  it('finds an action by a keyword, like any destination', () => {
    withActions([toggleRail()])
    fireEvent.change(input(), { target: { value: 'sidebar' } })
    expect(options().map((o) => o.textContent)).toEqual([expect.stringContaining('Toggle activity rail')])
  })
})

// The composer's toggles left the composer's row (redesign A2 Task 2) and are listed here under
// their own heading, next to the other things the palette DOES.
describe('CommandPalette toggles', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
  })

  const verify = (run = vi.fn()): PaletteAction => ({
    id: 'toggle-verify', label: 'Verify: turn on', group: 'Toggles', icon: 'shield',
    keywords: ['check'], shortcut: '/verify', run,
  })
  const rail: PaletteAction = {
    id: 'toggle-rail', label: 'Toggle activity rail', group: 'Toggles', icon: 'activity',
    keywords: ['sidebar'], shortcut: '⌘.', run: vi.fn(),
  }

  it('lists them under "Toggles", after the places and before Settings', () => {
    render(<CommandPalette commands={COMMANDS} projectName="Acme" hasSession onRun={vi.fn()}
      actions={[verify(), rail]} />)
    act(() => openCommandPalette())
    const groups = screen.getAllByRole('group').map((g) => g.getAttribute('aria-label'))
    expect(groups).toEqual(['Session', 'Acme', 'Toggles', 'Settings'])
    const toggles = screen.getByRole('group', { name: 'Toggles' })
    expect(within(toggles).getAllByRole('option').map((o) => o.id))
      .toEqual(['command-toggle-verify', 'command-toggle-rail'])
  })

  it('runs a toggle and shows the / command that does the same', () => {
    const run = vi.fn()
    render(<CommandPalette commands={COMMANDS} projectName="Acme" hasSession onRun={vi.fn()}
      actions={[verify(run)]} />)
    act(() => openCommandPalette())
    fireEvent.change(input(), { target: { value: 'verify' } })
    expect(screen.getByRole('option', { name: /verify: turn on/i }).textContent).toContain('/verify')
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(run).toHaveBeenCalledTimes(1)
  })

  it('finds a toggle by its heading, like a project destination by the project\'s name', () => {
    render(<CommandPalette commands={COMMANDS} projectName="Acme" hasSession onRun={vi.fn()}
      actions={[verify(), rail]} />)
    act(() => openCommandPalette())
    fireEvent.change(input(), { target: { value: 'toggles' } })
    // both are listed under Toggles now (the rail's toggle moved there from "Actions")
    expect(options().map((o) => o.id)).toEqual(['command-toggle-verify', 'command-toggle-rail'])
  })
})

// Redesign A2 Task 4: ⌘K is the home of every action that is not a decision.
describe('CommandPalette, the home of every action', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(Element.prototype as unknown as { scrollIntoView: unknown }).scrollIntoView = vi.fn()
  })
  afterEach(() => { vi.restoreAllMocks() })

  const pin = (run = vi.fn()): PaletteAction => ({
    id: 'session-pin', label: 'Pin session', group: 'Session', icon: 'pin', keywords: ['favourite'], run,
  })
  const del = (run = vi.fn()): PaletteAction => ({
    id: 'delete-project', label: 'Delete project', group: 'Project', icon: 'delete', keywords: ['remove'], run,
  })
  function withEverything(actions: PaletteAction[] = [pin(), del()]) {
    const onRun = vi.fn()
    render(<CommandPalette commands={COMMANDS} projectName="Acme" hasSession onRun={onRun}
      actions={actions} />)
    act(() => openCommandPalette())
    return onRun
  }

  // Motion only through the g-* classes: the overlay's arrival is the glitch-in (spec §2).
  it('opens with the glitch-in, and nothing of the old toast slide', () => {
    withEverything()
    expect(palette()).toHaveClass('g-glitch-in')
    expect(palette()!.className).not.toMatch(/toast-in|transition|shadow|rounded/)
  })

  it('leads its field with the accent ›, like the composer', () => {
    withEverything()
    const prompt = screen.getByTestId('palette-prompt')
    expect(prompt).toHaveTextContent('›')
    expect(prompt).toHaveAttribute('aria-hidden', 'true')
    expect(prompt.className).toContain('text-[var(--accent)]')
    expect(input()).toHaveAccessibleName(/search/i)
  })

  it('lists a session action with the session’s places, and a project action with the project’s', () => {
    withEverything()
    expect(within(screen.getByRole('group', { name: 'Session' })).getAllByRole('option').map((o) => o.id))
      .toEqual(['command-plan', 'command-session-pin'])
    expect(within(screen.getByRole('group', { name: 'Acme' })).getAllByRole('option').map((o) => o.id))
      .toEqual(['command-improve', 'command-delete-project'])
  })

  it('matches fuzzily on the label — letters in order, initials first', () => {
    withEverything()
    fireEvent.change(input(), { target: { value: 'dp' } })
    expect(selected()).toHaveTextContent('Delete project')
    fireEvent.change(input(), { target: { value: 'stg' } })
    expect(options().map((o) => o.textContent)).toEqual(['Settings'])
  })

  it('puts the best match on top, even when its group is listed lower', () => {
    const onRun = withEverything()
    fireEvent.change(input(), { target: { value: 'set' } })
    expect(screen.getAllByRole('group').map((g) => g.getAttribute('aria-label'))[0]).toBe('Settings')
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(onRun.mock.calls[0][0].id).toBe('settings')
  })

  // "The last used first", per viewer: what was chosen leads the list next time, under Recent.
  it('leads with what was used last, under Recent, and the selection starts on it', () => {
    const run = vi.fn()
    withEverything([pin(run), del()])
    fireEvent.change(input(), { target: { value: 'pin' } })
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(run).toHaveBeenCalledTimes(1)
    act(() => openCommandPalette())
    fireEvent.keyDown(input(), { key: 'Escape' })
    act(() => openCommandPalette())
    expect(screen.getAllByRole('group').map((g) => g.getAttribute('aria-label'))[0]).toBe('Recent')
    expect(selected()).toHaveTextContent('Pin session')
    // listed once: taken out of its own group, not repeated there
    expect(document.querySelectorAll('#command-session-pin')).toHaveLength(1)
    expect(JSON.parse(localStorage.getItem(PALETTE_RECENT_KEY)!)).toEqual(['session-pin'])
  })

  it('keeps the newest first across several uses', () => {
    const onRun = withEverything()
    fireEvent.change(input(), { target: { value: 'settings' } })
    fireEvent.keyDown(input(), { key: 'Enter' })
    act(() => openCommandPalette())
    fireEvent.change(input(), { target: { value: 'improve' } })
    fireEvent.keyDown(input(), { key: 'Enter' })
    act(() => openCommandPalette())
    const recent = screen.getByRole('group', { name: 'Recent' })
    expect(within(recent).getAllByRole('option').map((o) => o.textContent)).toEqual(['Improve', 'Settings'])
    expect(onRun).toHaveBeenCalledTimes(2)
  })

  it('opens in the default order when nothing was used', () => {
    withEverything()
    expect(screen.getAllByRole('group').map((g) => g.getAttribute('aria-label')))
      .toEqual(['Session', 'Acme', 'Settings'])
  })

  it('still opens and runs with storage blocked', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
    const onRun = withEverything()
    fireEvent.change(input(), { target: { value: 'settings' } })
    fireEvent.keyDown(input(), { key: 'Enter' })
    expect(onRun).toHaveBeenCalledTimes(1)
  })

  // Under a frame: nothing is sectioned, scored or rendered while the palette is closed.
  it('builds nothing while it is closed', () => {
    const actions = [pin(), del()]
    const spy = vi.spyOn(actions, 'filter')
    render(<CommandPalette commands={COMMANDS} projectName="Acme" hasSession onRun={vi.fn()}
      actions={actions} />)
    expect(spy).not.toHaveBeenCalled()
    act(() => openCommandPalette())
    expect(spy).toHaveBeenCalled()
  })
})
