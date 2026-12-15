import { useLayoutEffect, useState, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from './Icon'
import type { IconName } from './Icon'
import { useMenu } from './useMenu'

export type RowAction = {
  key: string
  label: string
  icon: IconName
  onSelect: () => void
  title?: string
  danger?: boolean
  href?: string          // an external link (PR, issue) rather than an action
  /** Why the action cannot be taken right now. The item stays in the menu, greyed, with the reason
   *  beside its label (and as its title), rather than vanishing without a word. */
  disabled?: string
}

/**
 * The secondary actions on a proposal card, behind one control.
 *
 * A single card could offer eight buttons at once — Why rejected, Open log, Explore, Retry, Take
 * over, Queue again, View diff, File as issue — and the one that mattered was never easy to find.
 *
 * The obvious fix, icon-only buttons with the words on hover, would have cost more than it saved:
 * hover does not exist on touch (Glyph is opened from a phone over the LAN), `title` is not a
 * reliable accessible name, and Dismiss is hard to undo — a rebus in front of a destructive action
 * is the wrong trade. So the words stay. The primary action of a card keeps its own button, and
 * everything else moves in here, where each item is an icon AND its label.
 */
export function RowMenu({ actions, label = 'More actions' }: { actions: RowAction[]; label?: string }) {
  // Escape, click-away, focus and keystroke containment are the same behaviours the project
  // header's view menu needs, so they live in one hook rather than in two components that drift.
  const { open, setOpen, close, box, trigger, panel, contain } = useMenu<HTMLSpanElement>()
  const pos = useFloatingPlace(open, trigger, panel, () => setOpen(false))

  if (!actions.length) return null

  return (
    <span className="relative inline-flex shrink-0" ref={box} {...contain}>
      <button
        ref={trigger}
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => (open ? close() : setOpen(true))}
        className="g-press px-1.5 py-0.5 text-[11px] leading-none border border-[var(--border)] bg-transparent text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--text)]"
      >
        ⋯
      </button>
      {/* Drawn on document.body, fixed to the trigger: inside the row it lengthened whatever list
          it sat in, and the bottom of the menu had to be scrolled to. React still bubbles its
          clicks and keys through this component, so the row underneath never sees them. */}
      {open && createPortal(
        <span role="menu" ref={panel}
          style={{ top: pos?.top ?? 0, right: pos?.right ?? 0, opacity: pos ? undefined : 0 }}
          className="g-glitch-in fixed z-[70] min-w-[11rem] border border-[var(--border-soft)] bg-[var(--panel)] py-1 flex flex-col shadow-lg">
          {actions.map((a) => {
            const content = (
              <>
                <Icon name={a.icon} size={11} />
                <span>{a.label}</span>
                {a.disabled && <span className="ml-auto pl-2 text-[10px] text-[var(--faint)]">{a.disabled}</span>}
              </>
            )
            const tone = a.disabled ? 'text-[var(--faint)] cursor-not-allowed'
              : a.danger ? 'text-[var(--danger)]' : 'text-[var(--text)]'
            const cls = `g-row flex items-center gap-2 px-2.5 py-1 text-[11px] text-left hover:bg-[var(--border)] focus:bg-[var(--border)] outline-none ${tone}`
            return a.href ? (
              <a key={a.key} role="menuitem" href={a.href} target="_blank" rel="noreferrer" title={a.title}
                onClick={() => setOpen(false)}
                className={cls}>
                {content}
              </a>
            ) : (
              <button key={a.key} role="menuitem" type="button" title={a.disabled ?? a.title}
                // aria-disabled, not `disabled`: a disabled button cannot take focus, and the arrow
                // keys (useMenu) would stop on it and never reach the items below.
                aria-disabled={a.disabled ? 'true' : undefined}
                onClick={() => { if (a.disabled) return; setOpen(false); a.onSelect() }}
                className={cls}>
                {content}
              </button>
            )
          })}
        </span>,
        document.body,
      )}
    </span>
  )
}

const GAP = 4
const EDGE = 8

/**
 * Where the floating panel goes: under the trigger, right edges lined up, or above it when there is
 * no room below (a row near the foot of the list). Measured once it is drawn — `null` until then,
 * and the panel stays transparent rather than hidden, so the item that takes focus can take it. A
 * scroll behind it closes it, as a native menu does, instead of leaving it hanging off nothing.
 */
function useFloatingPlace(
  open: boolean,
  trigger: RefObject<HTMLElement | null>,
  panel: RefObject<HTMLElement | null>,
  onScrollAway: () => void,
): { top: number; right: number } | null {
  const [pos, setPos] = useState<{ top: number; right: number } | null>(null)
  useLayoutEffect(() => {
    if (!open) { setPos(null); return }
    const place = () => {
      const t = trigger.current, p = panel.current
      if (!t || !p) return
      const r = t.getBoundingClientRect()
      const h = p.offsetHeight
      const below = r.bottom + GAP
      const above = r.top - GAP - h
      const top = below + h > window.innerHeight - EDGE && above >= EDGE ? above : below
      setPos({ top: Math.max(EDGE, top), right: Math.max(EDGE, window.innerWidth - r.right) })
    }
    place()
    const scrolled = (e: Event) => {
      // The target is the window itself for a page scroll, and that is no Node.
      if (!(e.target instanceof Node && panel.current?.contains(e.target))) onScrollAway()
    }
    window.addEventListener('resize', place)
    window.addEventListener('scroll', scrolled, true)
    return () => { window.removeEventListener('resize', place); window.removeEventListener('scroll', scrolled, true) }
    // onScrollAway is a fresh closure each render; it only ever closes this menu.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, trigger, panel])
  return pos
}
