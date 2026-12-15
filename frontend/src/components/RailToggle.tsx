import { useEffect, useId, type CSSProperties } from 'react'
import { useRail, useRailPrompts } from '../store/rail'
import { railChord } from '../lib/platform'
import { Icon } from './Icon'

// The one control for the activity rail, which is hidden until asked for (store/rail.ts). It sits in
// the top bar (and in the phone header, where the top bar is not shown). Icon-only; when the rail
// holds something waiting for the person, a --warn dot pulses beside the icon with the count — and
// it stays while the rail is open, so the count is never somewhere the person has to go looking.

export function RailToggle({ className = '' }: { className?: string }) {
  const open = useRail((s) => s.open)
  const waiting = useRailPrompts().length
  const countId = useId()
  const chord = railChord()
  return (
    <button
      type="button"
      onClick={() => useRail.getState().toggle()}
      aria-label="Activity"
      aria-expanded={open}
      aria-describedby={waiting ? countId : undefined}
      title={waiting
        ? `Activity — ${waiting} waiting for you (${chord})`
        : `${open ? 'Hide' : 'Show'} activity (${chord})`}
      className={`g-press shrink-0 flex items-center gap-1.5 px-1.5 py-[5px] hover:text-[var(--text)] ${open ? 'text-[var(--text)]' : 'text-[var(--muted)]'} ${className}`}
    >
      <Icon name="activity" size={16} />
      {waiting > 0 && (
        <span data-testid="rail-needs-you" className="flex items-center gap-1">
          <span
            aria-hidden="true"
            className="g-pulse block w-[7px] h-[7px] bg-[var(--warn)]"
            style={{ '--g-pulse-color': 'var(--warn)' } as CSSProperties}
          />
          <span aria-hidden="true" className="sys text-[11px] text-[var(--warn)]">{waiting}</span>
          <span id={countId} className="sr-only">{`${waiting} waiting for you`}</span>
        </span>
      )}
    </button>
  )
}

/** ⌘. / Ctrl . toggles the rail from anywhere — on window, like ⌘K, because the person is nearly
 *  always typing in the composer. Only the modified chord is claimed; a bare "." is a full stop. */
export function useRailShortcut(): void {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key === '.') {
        e.preventDefault()
        useRail.getState().toggle()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
}
