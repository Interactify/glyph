// "The last used first": the ids of the last few palette entries this viewer chose, newest first.
// Per viewer and per browser — a convenience, not state anything depends on — so it lives in
// localStorage, and every read and write is wrapped: a private window or blocked site data leaves
// the palette in its default order rather than broken.

export const PALETTE_RECENT_KEY = 'glyph-ui-palette-recent'
export const RECENT_LIMIT = 8

/**
 * Entries that never lead the list. "Approve all" flips its label with its state, and turning it on
 * also approves every prompt waiting: a muscle-memory ⌘K → Enter on the first row, which is what
 * "the last used first" invites, would do that without the person reading the row (final review M17).
 */
export const NEVER_RECENT: ReadonlySet<string> = new Set(['toggle-approve-all'])

// What this page last knew, for when storage cannot be read back (blocked): the choice made a
// moment ago still counts for as long as the page is open.
let memory: string[] = []

export function readRecent(): string[] {
  let raw: string | null
  try {
    raw = localStorage.getItem(PALETTE_RECENT_KEY)
  } catch {
    return memory
  }
  if (raw === null) return []
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed.filter((x): x is string => typeof x === 'string' && !NEVER_RECENT.has(x)).slice(0, RECENT_LIMIT)
  } catch {
    return []
  }
}

/** Record a use; returns the new list, newest first. */
export function rememberUse(id: string): string[] {
  if (NEVER_RECENT.has(id)) return readRecent()
  const next = [id, ...readRecent().filter((x) => x !== id)].slice(0, RECENT_LIMIT)
  memory = next
  try {
    localStorage.setItem(PALETTE_RECENT_KEY, JSON.stringify(next))
  } catch {
    /* blocked storage — remembered for this page only */
  }
  return next
}
