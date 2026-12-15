// Model servers as the Settings screen sees them — the pure half, mirroring
// backend/glyph/model_servers.py so a reference the screen writes is one the backend reads the same way.
import type { ModelServer } from './api'

/** Shown by GET in place of a stored key (backend/glyph/key_mask.py). Sending it back keeps the key. */
export const KEY_MASK = '••••••••'
export const PRIMARY_ID = 'primary'
export const PARALLEL_MIN = 1
export const PARALLEL_MAX = 16
/** `"<server id>::<model id>"` names a model on a server other than the primary. */
export const SEPARATOR = '::'

export const clampParallel = (n: number) =>
  Math.min(PARALLEL_MAX, Math.max(PARALLEL_MIN, Math.round(Number.isFinite(n) ? n : PARALLEL_MIN)))

/** `"mac::qwen3.8"` → `["mac", "qwen3.8"]`; `"qwen3.8:27b"` → `[null, "qwen3.8:27b"]` — Ollama's single
 *  colon is a tag, not a server. */
export function splitRef(ref: string): [string | null, string] {
  const at = (ref ?? '').indexOf(SEPARATOR)
  if (at > 0 && at + SEPARATOR.length < ref.length) return [ref.slice(0, at), ref.slice(at + SEPARATOR.length)]
  return [null, ref ?? '']
}

/** What a role field stores for `model` on `server`: the primary's models stay unqualified, as they
 *  always were, so a one-server install saves exactly what it saved before servers existed. */
export const qualify = (serverId: string, model: string, primary: boolean) =>
  primary ? model : `${serverId}${SEPARATOR}${model}`

/** The servers as edited. The primary's address and key ARE the top-level `base_url`/`api_key` —
 *  every older reader and writer knows only those two — so its row never holds its own copy. A blob
 *  saved before servers existed gets the primary the backend would migrate it to. */
export function serverRows(s: {
  base_url: string
  api_key: string
  api_key_set?: boolean
  model_servers?: ModelServer[]
}): ModelServer[] {
  const rows = s.model_servers?.length
    ? s.model_servers
    : [{ id: PRIMARY_ID, name: 'Primary', base_url: '', api_key: '', parallel: 1 }]
  const [primary, ...rest] = rows
  return [{ ...primary, base_url: s.base_url, api_key: s.api_key, api_key_set: s.api_key_set }, ...rest]
}

/** backend/glyph/model_servers.py `slug`, so an id made here is one the backend keeps as it is. */
export const slug = (text: string) =>
  (text ?? '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')

/** An id for a new row: its name's slug, suffixed when another row has it (`mac`, `mac-2`, …). The
 *  backend keeps a given id — it is what `"<id>::<model>"` references point at. */
export function newServerId(others: { id: string }[], name = ''): string {
  const taken = new Set(others.map((r) => r.id))
  const base = slug(name) || 'server'
  let id = base
  for (let n = 2; taken.has(id); n++) id = `${base}-${n}`
  return id
}

/** Every settings field that names a model, and so may name a server. */
export const MODEL_FIELDS = [
  'model', 'utility_model', 'execution_model', 'decomposition_model', 'verification_model',
  'escalation_model',
] as const
