import { useState } from 'react'
import { useSettings } from '../../store/settings'
import { sectionIsDirty, type Section } from './sections'

/** A section's own Save: on only while something in THIS section differs from what is saved, and
 *  it sends only this section's keys (store/settings `saveSection`). Another section's unsaved edits
 *  stay on screen, unsaved. */
export function SectionSave({ section, note }: { section: Section; note?: string }) {
  const { dirtyKeys, saveSection, saved } = useSettings()
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const dirty = sectionIsDirty(section, dirtyKeys())
  const save = async () => {
    setBusy(true)
    try {
      await saveSection(section.keys, { servers: !!section.servers })
      setDone(true)          // a save that did not land says so in a toast, and leaves `saved` off
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="sticky bottom-0 -mx-4 md:-mx-6 mt-6 flex flex-wrap items-center gap-3 border-t border-[var(--border-soft)] bg-[var(--bg)] px-4 md:px-6 py-3">
      <button
        type="button"
        className="g-press border border-[var(--accent)] bg-[var(--accent)] text-[var(--on-accent)] hover:brightness-110 px-4 py-2 font-medium min-h-[44px] md:min-h-0 md:py-1.5 disabled:opacity-40 disabled:cursor-not-allowed"
        disabled={!dirty || busy}
        onClick={() => void save()}
      >
        Save
      </button>
      {dirty
        ? <span className="text-xs text-[var(--muted)]">Unsaved changes in this section</span>
        : done && saved && <span className="text-xs text-[var(--accent)]">✓ Saved{note ? ` — ${note}` : ''}</span>}
    </div>
  )
}
