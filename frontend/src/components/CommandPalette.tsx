import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { Icon } from './Icon'
import { SectionHeader } from './ui'
import { useConfirm } from '../store/confirm'
import {
  COMMANDS, commandSections, filterSections, type Command, type PaletteAction, type PaletteEntry,
} from '../lib/commands'
import { readRecent, rememberUse } from '../lib/paletteRecent'

// One keystroke to everywhere. 22 panels behind ⌘K is fine; 22 tabs on screen is not — so this is
// additive on purpose: the sidebar and the tab strips stay exactly where they were, and nothing can
// become unreachable because a destination was forgotten here.
//
// The list is sectioned Session, Project, Go to, Toggles, Settings, and the project's section is
// headed by the project's real name. `projectName` and `hasSession` are all that takes: App already
// resolves both. What it can DO comes in as `actions` (lib/paletteRegistry.ts).
const OPEN_EVENT = 'glyph:command-palette'

/** What the top bar's ⌘K button does: exactly what the chord does — toggles the palette, and never
 *  opens it over a pending confirmation. A window event, so the palette keeps its own state. */
export function openCommandPalette() {
  window.dispatchEvent(new Event(OPEN_EVENT))
}

type Entry = PaletteEntry

// A stable empty default: a fresh `[]` per render would defeat the memo below.
const NO_ACTIONS: PaletteAction[] = []

// ⌘K is the home of every action that is not a decision (redesign A2 Task 4). One list, grouped
// Session, Project (headed by the project's name), Go to, Toggles, Settings (lib/commands.ts), led by
// what this viewer used last; typing ranks it fuzzily (lib/fuzzy.ts).
//
// It has to open in under a frame, so nothing is built while it is closed: the sections are computed
// only when it is open, and the component is memoised so the app re-rendering around it (a status
// change, a streamed token) does not re-render it at all.
export const CommandPalette = memo(function CommandPalette({
  onRun,
  commands = COMMANDS,
  actions = NO_ACTIONS,
  projectName,
  hasSession,
  noProject,
}: {
  onRun: (c: Command) => void
  commands?: Command[]
  /** Things to DO rather than places to go; each runs its own `run` instead of `onRun`. */
  actions?: PaletteAction[]
  projectName?: string | null
  hasSession?: boolean
  /** A No-project chat is on screen: nothing leads to a project page. */
  noProject?: boolean
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [index, setIndex] = useState(0)
  // "The last used first": read when the palette opens, written when something is chosen.
  const [recent, setRecent] = useState<string[]>([])
  const rows = useRef<Record<string, HTMLButtonElement | null>>({})

  const sections = useMemo(
    () => (open
      ? filterSections(commandSections(commands, { projectName, hasSession, noProject }, actions), query, recent)
      : []),
    [open, commands, actions, projectName, hasSession, noProject, query, recent],
  )
  // The selection moves through what is ON SCREEN, in the order it is on screen — one list, read
  // top to bottom, straight across the headings. An index that restarted at each section would make
  // the arrow keys mean something different depending on where you already were.
  const results = useMemo(() => sections.flatMap((s) => s.commands), [sections])
  // Each row's place in that one list, looked up once per list rather than searched for per row.
  const place = useMemo(() => new Map(results.map((c, i) => [c.id, i])), [results])
  // The list shrinks under the cursor as the query changes, so the index is clamped on read as well
  // as reset on type — an index past the end must never resolve to "no selection but Enter works".
  const sel = Math.min(index, Math.max(results.length - 1, 0))
  const current = results[sel]

  // On window, not on the palette: the person reaching for ⌘K is nearly always mid-sentence in the
  // composer, which owns the keyboard. Only the modified chord is claimed — a bare "k" is a letter
  // and belongs to whatever field the person is typing in.
  useEffect(() => {
    const toggle = () => {
      setQuery('')
      setIndex(0)
      setRecent(readRecent())
      setOpen((o) => (o ? false : !useConfirm.getState().open))
    }
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        // Closing is always allowed; OPENING is not, while a confirmation is pending. A confirm
        // dialog is the app blocking on an answer — a promise is suspended behind it and the
        // handler that asked cannot continue — so putting a navigation box on top of the sentence
        // being agreed to has no good outcome: at z-[70] it covers the question, and every route
        // out of it either leaves the caller hanging or answers for the person. The question is one
        // Escape away, and ⌘K works again the moment it has been answered.
        toggle()
        return
      }
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    window.addEventListener(OPEN_EVENT, toggle)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener(OPEN_EVENT, toggle)
    }
  }, [])

  // Moving the selection with the keyboard is worth nothing if the row scrolls out of the box.
  useEffect(() => {
    if (!open || !current) return
    rows.current[current.id]?.scrollIntoView?.({ block: 'nearest' })
  }, [open, current])

  if (!open) return null

  const choose = (c: Entry | undefined) => {
    if (!c) return
    setOpen(false)
    setRecent(rememberUse(c.id))
    if ('run' in c) c.run()
    else onRun(c)
  }

  // Nothing typed into the palette leaves the palette. React runs its handlers on the app's ROOT
  // container, so a key this component had already acted on went on bubbling to `window` afterwards
  // — and `ConfirmDialog` listens there, for as long as it is open, for exactly Enter ("yes, discard
  // it") and Escape ("no"). Someone facing "discard these changes?" who reached for ⌘K and Enter to
  // go somewhere else confirmed the discard, from behind a box that covered it at z-[70].
  //
  // `preventDefault` is not the fix — that stops the browser's default, not the propagation — and
  // fixing only Enter would leave Escape, and every global shortcut written after this one. So the
  // containment is the whole palette and every key, and the two keys the window listener used to
  // handle on its behalf (⌘K to toggle, Escape to close) are handled here now that it can no longer
  // see them.
  const contain = (e: React.KeyboardEvent) => {
    e.stopPropagation()
    const chord = (e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'k'
    if (chord || e.key === 'Escape') {
      e.preventDefault()
      setOpen(false)
    }
  }

  const onInputKey = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setIndex((i) => Math.min(i + 1, results.length - 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setIndex((i) => Math.max(i - 1, 0))
    } else if (e.key === 'Enter') {
      e.preventDefault()
      choose(current)
    }
  }

  return (
    <div
      className="fixed inset-0 z-[70] flex items-start justify-center bg-black/60 pt-[12vh]"
      onClick={() => setOpen(false)}
      onKeyDown={contain}
      // The release of a key nothing here acted on still bubbles. No global listener reads keyup
      // today; the point of containing the palette is that the next one written does not have to
      // know this component exists.
      onKeyUp={(e) => e.stopPropagation()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        className="g-glitch-in w-[min(560px,92vw)] overflow-hidden border border-[var(--border-soft)] bg-[var(--panel)]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* V1 cleanup: this row alone draws the focus frame (:focus-within, accent) — the input keeps
            g-no-ring so its own :focus-visible ring doesn't double it. */}
        <div className="flex items-center gap-2 border-b border-[var(--border-soft)] px-3 py-2.5 focus-within:border-[var(--accent)]">
          <span data-testid="palette-prompt" aria-hidden="true" className="shrink-0 text-[var(--accent)]">›</span>
          <input
            autoFocus
            role="combobox"
            aria-expanded
            aria-controls="command-palette-list"
            aria-activedescendant={current ? `command-${current.id}` : undefined}
            aria-label="Search actions and places"
            placeholder="Do or go to… (↑↓ to move, Enter to run, Esc to close)"
            className="g-no-ring w-full bg-transparent text-sm text-[var(--text)] outline-none placeholder:text-[var(--faint)]"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value)
              setIndex(0)
            }}
            onKeyDown={onInputKey}
          />
        </div>

        <div
          id="command-palette-list"
          role="listbox"
          aria-label="Actions and places"
          className="max-h-[50vh] overflow-y-auto py-1"
        >
          {sections.map((s) => (
            // `group` inside a listbox is the ARIA for exactly this: rows that belong together
            // under a name. The header is a label, not a destination — it has no `option` role, so
            // the arrow keys pass straight over it.
            <div key={s.id} role="group" aria-label={s.title}>
              {/* Already announced as the group's label — as text it would be read twice. */}
              <div aria-hidden>
                <SectionHeader className="truncate px-3 pb-1 pt-2">{s.title}</SectionHeader>
              </div>
              {s.commands.map((c) => {
                // The one index the selection uses: this row's place in the whole visible list.
                const i = place.get(c.id) ?? -1
                return (
                  <button
                    key={c.id}
                    id={`command-${c.id}`}
                    ref={(el) => { rows.current[c.id] = el }}
                    type="button"
                    role="option"
                    aria-selected={i === sel}
                    // Keep the caret in the field: the arrow keys and Enter live on the input, and
                    // a click that stole focus would leave the palette unusable from the keyboard.
                    onMouseDown={(e) => e.preventDefault()}
                    onMouseEnter={() => setIndex(i)}
                    onClick={() => choose(c)}
                    className={`g-row flex w-full items-center gap-2.5 px-3 py-2 text-left text-sm ${
                      i === sel ? 'bg-[var(--accent-soft)] text-[var(--text)]' : 'text-[var(--muted)]'
                    }`}
                  >
                    <Icon name={c.icon} size={14} className="shrink-0 text-[var(--accent)]" />
                    <span className="flex-1 truncate">{c.label}</span>
                    {'shortcut' in c && c.shortcut && (
                      // --muted on the selected row: --faint on --accent-soft is below 4.5:1 in every
                      // theme (themes.test.ts holds the pairs this screen paints).
                      <kbd className={`sys shrink-0 text-[11px] ${i === sel ? 'text-[var(--muted)]' : 'text-[var(--faint)]'}`}>{c.shortcut}</kbd>
                    )}
                  </button>
                )
              })}
            </div>
          ))}
          {results.length === 0 && (
            <div className="px-3 py-6 text-center text-xs text-[var(--faint)]">
              No match for “{query.trim()}”
            </div>
          )}
        </div>
      </div>
    </div>
  )
})
