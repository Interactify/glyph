import { useCallback, useEffect, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'

/**
 * The behaviours every menu in this app shares, in one place.
 *
 * `RowMenu` (secondary actions on a card) and `TabMenu` (which view of a project you are looking
 * at) look nothing alike and belong in different parts of the screen, but a person expects exactly
 * the same things of both: Escape closes it, a click anywhere else closes it, the keyboard goes
 * into the list when it opens and comes back to the control when it shuts. Written twice, those
 * drift — one grows arrow keys, the other forgets to give focus back — so they are written here.
 *
 * The containment is the part that is not obvious. `ConfirmDialog` listens on `window` for Enter
 * ("yes, discard it") and Escape ("no") for as long as it is open, and React runs its handlers on
 * the app's ROOT container: a key a menu has already acted on goes on bubbling up to that listener
 * afterwards. The palette paid for this once (1339415) and `ConfirmDialog` grew a `defaultPrevented`
 * backstop after it — but that backstop only helps the listeners that check it, so an open menu
 * stops its keystrokes itself, all of them, rather than trusting the other end.
 */
export function useMenu<T extends HTMLElement = HTMLElement>() {
  const [open, setOpen] = useState(false)
  /** Wraps the trigger AND the panel: "outside" is measured from here, and the items are found
   *  inside it — one ref rather than two, since only the open panel holds any `role="menuitem"`. */
  const box = useRef<T>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  /** The open panel, when it is drawn somewhere else in the page (RowMenu floats it on
   *  document.body so it lies over a scrolling list instead of lengthening it). Inside it counts as
   *  inside the menu, and the items are found there. */
  const panel = useRef<HTMLElement>(null)

  /** Close and hand the keyboard back to the control that opened it. Skipped when the menu is
   *  closing because the person clicked or looked somewhere else — pulling focus back then would
   *  yank them out of wherever they just went. */
  const close = useCallback((refocus = true) => {
    setOpen(false)
    if (refocus) trigger.current?.focus()
  }, [])

  // The fallbacks, for the keystroke or the click that never reaches this component at all.
  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => {
      const t = e.target as Node
      if (panel.current?.contains(t)) return
      if (box.current && !box.current.contains(t)) setOpen(false)
    }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', away)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('mousedown', away); document.removeEventListener('keydown', esc) }
  }, [open])

  const itemsOf = () =>
    Array.from((panel.current ?? box.current)?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])

  // Opening with the mouse and then reaching for the keyboard is the common case, so the list takes
  // focus — on the item you are already on, when there is one, so Enter is a no-op rather than a
  // surprise.
  useEffect(() => {
    if (!open) return
    const items = itemsOf()
    if (!items.length) return
    ;(items.find((i) => i.getAttribute('aria-current') === 'true') ?? items[0]).focus()
  }, [open])

  const move = (delta: number) => {
    const items = itemsOf()
    if (!items.length) return
    const at = items.indexOf(document.activeElement as HTMLElement)
    const next = at < 0 ? 0 : Math.min(Math.max(at + delta, 0), items.length - 1)
    items[next].focus()
  }

  /** Spread onto the element that wraps the trigger and the panel. */
  const contain = {
    onKeyDown: (e: ReactKeyboardEvent) => {
      if (!open) return          // closed, this is just a button — the app's shortcuts are its own
      e.stopPropagation()
      if (e.key === 'Escape') { e.preventDefault(); close() }
      else if (e.key === 'ArrowDown') { e.preventDefault(); move(1) }
      else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1) }
      else if (e.key === 'Home') { e.preventDefault(); move(-Infinity) }
      else if (e.key === 'End') { e.preventDefault(); move(Infinity) }
    },
    // The release of a key nothing here acted on still bubbles. No global listener reads keyup
    // today; the point is that the next one written does not have to know this menu exists.
    onKeyUp: (e: ReactKeyboardEvent) => { if (open) e.stopPropagation() },
  }

  return { open, setOpen, close, box, trigger, panel, contain }
}
