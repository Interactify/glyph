import { render, screen, fireEvent, act, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { TabMenu, type MenuTab } from './TabMenu'
import { ConfirmDialog } from './ConfirmDialog'
import { confirmAction, useConfirm } from '../store/confirm'

// A small, fixed list. These tests are about the control, not about which tabs a project has (that
// is ProjectPanel's own file) — but it keeps the real shape: one group of one, one group of two.
type Id = 'improve' | 'atlas' | 'parts' | 'overview'
const TABS: MenuTab<Id>[] = [
  { id: 'improve', label: 'Improve', icon: 'refresh', group: 'Work' },
  { id: 'atlas', label: 'Atlas', icon: 'branch', group: 'Structure' },
  { id: 'parts', label: 'Parts', icon: 'project', group: 'Structure' },
  { id: 'overview', label: 'Overview', icon: 'project', group: 'Setup' },
]

const trigger = () => screen.getByRole('button', { name: /^view /i })
const menu = () => screen.queryByRole('menu')
const items = () => screen.getAllByRole('menuitem')

function setup(current: Id = 'improve') {
  const onSelect = vi.fn()
  const utils = render(<TabMenu tabs={TABS} current={current} onSelect={onSelect} />)
  return { onSelect, ...utils }
}

describe('TabMenu', () => {
  // The whole remaining job of this strip, now that ⌘K does the navigating: telling a person where
  // they are. A control labelled "Menu" (or "⋯", the other menu in this codebase) answers nothing.
  it('names the view you are on without being opened', () => {
    setup('improve')
    expect(menu()).toBeNull()
    expect(trigger()).toHaveTextContent('Improve')
  })

  it('names a different one when you are on a different one', () => {
    const { rerender } = setup('improve')
    rerender(<TabMenu tabs={TABS} current="atlas" onSelect={vi.fn()} />)
    expect(trigger()).toHaveTextContent('Atlas')
    expect(trigger()).not.toHaveTextContent('Improve')
  })

  // Five of the eight are alternative views of one thing. Flat, that reads as eight destinations;
  // grouped, it reads as three questions — which is the point of grouping them at all.
  it('shows every view under the heading it belongs to', () => {
    setup()
    fireEvent.click(trigger())
    const group = (name: string) => within(screen.getByRole('group', { name }))
    expect(group('Work').getByRole('menuitem', { name: 'Improve' })).toBeInTheDocument()
    expect(group('Structure').getByRole('menuitem', { name: 'Atlas' })).toBeInTheDocument()
    expect(group('Structure').getByRole('menuitem', { name: 'Parts' })).toBeInTheDocument()
    expect(group('Setup').getByRole('menuitem', { name: 'Overview' })).toBeInTheDocument()
    expect(items()).toHaveLength(TABS.length)   // and nothing is left out of the list
  })

  it('marks the one you are on inside the list too', () => {
    setup('atlas')
    fireEvent.click(trigger())
    expect(screen.getByRole('menuitem', { name: 'Atlas' })).toHaveAttribute('aria-current', 'true')
    expect(screen.getByRole('menuitem', { name: 'Parts' })).not.toHaveAttribute('aria-current')
  })

  it('switches to the one that was chosen, and closes', () => {
    const { onSelect } = setup()
    fireEvent.click(trigger())
    fireEvent.click(screen.getByRole('menuitem', { name: 'Parts' }))
    expect(onSelect).toHaveBeenCalledWith('parts')
    expect(menu()).toBeNull()
  })

  // The dropdown is where a person finds out the palette exists. A shortcut nobody is told about
  // is a shortcut for the person who wrote it.
  it('points at ⌘K for everywhere this list does not go', () => {
    const platform = vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel')
    setup()
    fireEvent.click(trigger())
    expect(within(screen.getByRole('menu')).getByText(/⌘K/)).toBeInTheDocument()
    platform.mockRestore()
  })

  it('says Ctrl K off a Mac, the chord that works there', () => {
    const platform = vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Win32')
    setup()
    expect(trigger().getAttribute('title')).toMatch(/Ctrl K/)
    fireEvent.click(trigger())
    expect(within(screen.getByRole('menu')).getByText(/Ctrl K/)).toBeInTheDocument()
    expect(within(screen.getByRole('menu')).queryByText(/⌘/)).toBeNull()
    platform.mockRestore()
  })

  it('closes on Escape without switching anything', () => {
    const { onSelect } = setup()
    fireEvent.click(trigger())
    fireEvent.keyDown(items()[0], { key: 'Escape' })
    expect(menu()).toBeNull()
    expect(onSelect).not.toHaveBeenCalled()
    expect(trigger()).toHaveFocus()   // and the keyboard is left where it started, not on <body>
  })

  it('closes when the click lands somewhere else entirely', () => {
    setup()
    fireEvent.click(trigger())
    fireEvent.mouseDown(document.body)
    expect(menu()).toBeNull()
  })

  it('opens onto the view you are on, and moves with the arrows', () => {
    setup('atlas')
    fireEvent.click(trigger())
    expect(screen.getByRole('menuitem', { name: 'Atlas' })).toHaveFocus()
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' })
    expect(screen.getByRole('menuitem', { name: 'Parts' })).toHaveFocus()
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowUp' })
    expect(screen.getByRole('menuitem', { name: 'Atlas' })).toHaveFocus()
  })
})

// The lesson this codebase paid for twice: a keystroke that escapes an overlay answers the dialog
// underneath it. `ConfirmDialog` listens on `window` for Enter ("yes, discard it") and Escape ("no")
// for as long as it is open, and React runs its handlers on the app's ROOT container — so a key
// this menu has already acted on goes on bubbling to that listener afterwards unless it is stopped.
describe('TabMenu and a confirmation dialog', () => {
  beforeEach(() => {
    useConfirm.setState({ open: false, opts: null, resolve: null, checked: false })
  })

  /** The confirmation's answer arrives two microtasks after `respond`, so a single `await` reports
   *  "never answered" even when it just was — an assertion that cannot fail is worse than none. */
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })

  function overADialog() {
    const onSelect = vi.fn()
    const answered = vi.fn()
    render(
      <div>
        <TabMenu tabs={TABS} current="improve" onSelect={onSelect} />
        <ConfirmDialog />
      </div>,
    )
    fireEvent.click(trigger())
    act(() => { void confirmAction({ title: 'Discard these changes?', danger: true }).then(answered) })
    return { onSelect, answered }
  }

  it('does not decline the dialog underneath with the Escape that closed it', async () => {
    const { answered } = overADialog()
    fireEvent.keyDown(items()[0], { key: 'Escape' })
    expect(menu()).toBeNull()
    await settle()
    expect(answered).not.toHaveBeenCalled()
    expect(useConfirm.getState().open).toBe(true)
    expect(screen.getByText('Discard these changes?')).toBeInTheDocument()
  })

  it('does not confirm the dialog underneath with an Enter pressed in the list', async () => {
    const { answered } = overADialog()
    fireEvent.keyDown(items()[0], { key: 'Enter' })
    await settle()
    expect(answered).not.toHaveBeenCalled()
    expect(useConfirm.getState().open).toBe(true)
  })

  // Stated without the dialog, because this is the lock that actually has to be there. The two
  // tests above pass on EITHER lock — this one, or `ConfirmDialog` ignoring a keystroke another
  // handler has claimed (`e.defaultPrevented`, added after the palette). A menu that only calls
  // `preventDefault` leans on that backstop and leaks to every OTHER window listener, the ones
  // written after this menu by someone who has never heard of it.
  it('lets no keystroke out to a global shortcut while it is open', () => {
    const global = vi.fn()
    window.addEventListener('keydown', global)
    try {
      setup()
      for (const key of ['a', 'ArrowDown', 'ArrowUp', 'Enter', 'Escape', 'Tab', 'Delete']) {
        if (!menu()) fireEvent.click(trigger())   // Escape closes it; each key gets it freshly open
        global.mockClear()
        const target = document.activeElement ?? items()[0]
        fireEvent.keyDown(target, { key })
        if (menu()) fireEvent.keyUp(target, { key })   // still open: the release bubbles too
        expect(global, `${key} escaped the menu`).not.toHaveBeenCalled()
      }
    } finally {
      window.removeEventListener('keydown', global)
    }
  })
})
