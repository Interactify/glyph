import { Icon } from './Icon'
import type { IconName } from './Icon'
import { Button } from './ui/Button'
import { useMenu } from './useMenu'
import { paletteChord } from '../lib/platform'

export type MenuTab<T extends string = string> = {
  id: T
  label: string
  icon: IconName
  /** The question this view answers. Views sharing one are shown together, in the order the list
   *  first mentions each group — so the list that defines the tabs also defines the sections. */
  group: string
}

/**
 * Which view of a thing you are looking at, and how to get to the others — in one slot.
 *
 * The project header used to spend its whole width on eight buttons, one per tab, on a screen the
 * owner already called too full. Now that ⌘K reaches all of them (and the other twenty panels), a
 * strip of buttons is no longer how anyone navigates — so this control keeps the half that a
 * palette cannot do: saying, without being asked, where you currently are. Hence the label is the
 * open view's own name and never a generic "Menu"; a control that has to be opened to answer
 * "where am I" would be worse than the eight buttons it replaced.
 *
 * The list is grouped because most of these are alternative views of ONE thing rather than separate
 * destinations, and eight flat rows say the opposite. The ⌘K line at the bottom is where a person
 * finds out the palette exists at all.
 *
 * Open/close, focus and keystroke containment come from `useMenu`, shared with `RowMenu` — see
 * there for why an open menu swallows every key it sees.
 */
export function TabMenu<T extends string>({ tabs, current, onSelect }: {
  tabs: MenuTab<T>[]
  current: T
  onSelect: (id: T) => void
}) {
  const { open, setOpen, close, box, trigger, contain } = useMenu<HTMLDivElement>()

  const here = tabs.find((t) => t.id === current) ?? tabs[0]
  if (!here) return null

  const groups: { name: string; items: MenuTab<T>[] }[] = []
  for (const t of tabs) {
    const found = groups.find((g) => g.name === t.group)
    if (found) found.items.push(t)
    else groups.push({ name: t.group, items: [t] })
  }

  return (
    <div className="relative inline-flex shrink-0" ref={box} {...contain}>
      <Button
        ref={trigger}
        variant="subtle"
        size="sm"
        aria-haspopup="menu"
        aria-expanded={open}
        title={`Switch view — or press ${paletteChord()} to go anywhere in Glyph`}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <span className="eyebrow">View</span>
        <Icon name={here.icon} size={12} />
        <span className="text-[var(--text)]">{here.label}</span>
        <span aria-hidden="true" className="text-[var(--faint)]">▾</span>
      </Button>

      {open && (
        <div
          role="menu"
          aria-label="Views"
          className="g-glitch-in absolute right-0 top-full z-20 mt-1 flex min-w-[13rem] flex-col border border-[var(--border-soft)] bg-[var(--panel)] py-1"
        >
          {groups.map((g) => (
            <div key={g.name} role="group" aria-label={g.name}>
              {/* The heading is named on the group itself, so it is announced once rather than
                  read out again as a row of its own. */}
              <div aria-hidden="true" className="eyebrow px-2.5 pb-0.5 pt-1.5">
                {g.name}
              </div>
              {g.items.map((t) => {
                const isHere = t.id === current
                return (
                  <button
                    key={t.id}
                    type="button"
                    role="menuitem"
                    aria-current={isHere ? 'true' : undefined}
                    onClick={() => { close(); onSelect(t.id) }}
                    className={`g-row flex w-full items-center gap-2 px-2.5 py-1 text-left text-xs outline-none hover:bg-[var(--border)] focus:bg-[var(--border)] ${
                      isHere ? 'text-[var(--text)]' : 'text-[var(--muted)] hover:text-[var(--text)] focus:text-[var(--text)]'
                    }`}
                  >
                    <Icon name={t.icon} size={12} className={isHere ? 'text-[var(--accent)]' : ''} />
                    <span className="flex-1">{t.label}</span>
                    {isHere && <Icon name="check" size={12} className="text-[var(--accent)]" />}
                  </button>
                )
              })}
            </div>
          ))}
          <div className="mt-1 border-t border-[var(--border-soft)] px-2.5 pb-1 pt-1.5 text-[10px] text-[var(--faint)]">
            <kbd className="border border-[var(--border-soft)] px-1 py-px">{paletteChord()}</kbd> for everywhere else
          </div>
        </div>
      )}
    </div>
  )
}
