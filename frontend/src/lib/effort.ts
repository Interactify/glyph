// Reasoning effort — the one level list every surface that sets it must reuse, so no select can
// drift out of sync with another. Mirrors backend/glyph/agent/effort.py LADDER.
//
// The names say what the person wants. Which `reasoning_effort` value gives it is measured per model
// (backend/glyph/agent/effort_calibration.py): on GLM-5.3-Flash `high` sent as named thinks LESS than
// `medium`. `minimal` is gone for the same reason — its place depended on the model.
export const EFFORT_LEVELS = ['off', 'low', 'medium', 'high'] as const

// What a level means before the configured model is measured: only the order, nothing measured on
// another model. Once measured, Settings carries `effort_levels` and the `/think` list shows that.
export const EFFORT_COST: Record<(typeof EFFORT_LEVELS)[number], string> = {
  off: 'no thinking',
  low: 'least thinking',
  medium: 'more thinking',
  high: 'most thinking',
}
