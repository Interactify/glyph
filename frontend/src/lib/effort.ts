// Default reasoning effort ladder when a model server does not advertise per-model levels.
// Mirrors backend/glyph/agent/effort.py LADDER.
export const EFFORT_LEVELS = ['off', 'low', 'medium', 'high'] as const

// Full vocabulary of named levels servers may advertise via `/v1/models` `reasoning_efforts`.
export const KNOWN_EFFORT_LEVELS = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'] as const

// Human-readable hints for `/think` completions when calibration hints are absent.
export const EFFORT_COST: Record<string, string> = {
  off: 'no thinking',
  minimal: 'minimal thinking',
  low: 'least thinking',
  medium: 'more thinking',
  high: 'most thinking',
  xhigh: 'extra high thinking',
  max: 'maximum thinking',
}

/** Effort levels to offer for a model: the server's advertised `reasoning_efforts` when present
 *  (e.g. Slipstream), else the default 4-level ladder. Keeps an already-selected value visible so
 *  switching models never silently blanks out a select. */
export function effortLevelsFor(
  advertised?: readonly string[] | null,
  current?: string | null,
): string[] {
  const base = advertised && advertised.length > 0 ? [...advertised] : [...EFFORT_LEVELS]
  if (current && !base.includes(current)) {
    base.push(current)
  }
  return base
}
