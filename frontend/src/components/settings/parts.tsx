// The small controls the Settings sections share, moved here unchanged from SettingsPanel.tsx.
import { useEffect, useState, type ReactNode } from 'react'
import { Icon } from '../Icon'
import { INPUT } from '../ui'
import { KEY_MASK, PARALLEL_MAX, PARALLEL_MIN, clampParallel, qualify, splitRef } from '../../lib/modelServers'
import type { Theme } from '../../themes'
import type { Motion } from '../../motion/useMotion'

export const TYPE_A_NAME = '__type_a_model_name__'

// Appearance (redesign A1 Task 5). Motion's three levels, in the order picked, each with the
// spec's one-line hint word for word.
export const MOTION_OPTIONS: { value: Motion; hint: string }[] = [
  { value: 'full', hint: 'the pixel field and every animation' },
  { value: 'reduced', hint: 'no loops, instant entrances' },
  { value: 'off', hint: 'nothing moves' },
]

// One theme option: a swatch strip of its bg/panel/accent/success/warn/danger, its name, and the
// active one marked. The strip reads the theme's OWN tokens directly (not the live CSS custom
// properties), so every option shows its real colours regardless of which theme is applied right
// now — the one thing a `var(--bg)` swatch could never do for the theme that is not active.
const SWATCH_TOKENS = ['--bg', '--panel', '--accent', '--success', '--warn', '--danger'] as const

export function ThemeOption({ theme, active, onSelect }: { theme: Theme; active: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onSelect}
      className={`g-press flex items-center gap-2 rounded-lg border px-2 py-2 text-left min-h-[44px] md:min-h-0 ${
        active
          ? 'border-[var(--accent)] bg-[var(--accent-soft)]'
          : 'border-[var(--border-soft)] bg-[var(--panel)] hover:border-[var(--border)]'
      }`}
    >
      <span className="flex overflow-hidden rounded border border-[var(--border-soft)] shrink-0">
        {SWATCH_TOKENS.map((token) => (
          <span key={token} className="h-5 w-3" style={{ backgroundColor: theme.tokens[token] }} />
        ))}
      </span>
      <span className="flex-1 text-xs text-[var(--text)] truncate">{theme.name}</span>
      {active && <Icon name="check" className="w-3.5 h-3.5 text-[var(--accent)] shrink-0" />}
    </button>
  )
}

/** One server's models in a picker. The primary's are offered unqualified (as they were before there
 *  were servers); every other server's as `"<id>::<model>"`. */
export type PickerGroup = { id: string; name: string; primary: boolean; models: string[] }

/** What a saved name the lists do not offer is shown as — never silently as some other model. */
function staleLabel(value: string, groups: PickerGroup[]): string {
  const [sid, model] = splitRef(value)
  if (!sid) return `${value} — not offered by this provider`
  const server = groups.find((g) => g.id === sid)
  return server ? `${model} — not listed by ${server.name}` : `${model} on ${sid} (missing server)`
}

/** A model field: the servers' lists when they gave one, a text box when none did — and always a
 *  way to type a name a server runs but does not list (DS4's aliases, a model not loaded yet).
 *  Filling the list automatically must not take typing away. With more than one server, each
 *  server's models sit under its name. */
export function ModelPicker({ value, onChange, groups, emptyLabel, emptyDisabled, placeholder, className, disabled }: {
  value: string
  onChange: (v: string) => void
  groups: PickerGroup[]
  emptyLabel: string
  emptyDisabled: boolean
  placeholder: string
  className: string
  disabled?: boolean
}) {
  const [typing, setTyping] = useState(false)
  const offeredValues = new Set(groups.flatMap((g) => g.models.map((m) => qualify(g.id, m, g.primary))))
  const [sid] = splitRef(value)
  const missing = !!sid && !groups.some((g) => g.id === sid)
  if (offeredValues.size === 0 || typing) {
    return (
      <>
        <div className="flex gap-2 items-center w-full">
          <input className={className} value={value} disabled={disabled} placeholder={placeholder}
                 onChange={(e) => onChange(e.target.value)} />
          {typing && offeredValues.size > 0 && (
            <button type="button" className="g-press text-xs text-[var(--accent)] whitespace-nowrap hover:underline"
                    onClick={() => setTyping(false)}>
              Pick from list
            </button>
          )}
        </div>
        {missing && (
          <span className="mt-1 block text-[10px] text-[var(--warn)]">
            {staleLabel(value, groups)} — no server with that id is configured
          </span>
        )}
      </>
    )
  }
  const multi = groups.length > 1
  return (
    <select className={className} value={value} disabled={disabled}
            onChange={(e) => (e.target.value === TYPE_A_NAME ? setTyping(true) : onChange(e.target.value))}>
      <option value="" disabled={emptyDisabled}>{emptyLabel}</option>
      {value && !offeredValues.has(value) && <option value={value}>{staleLabel(value, groups)}</option>}
      {multi
        ? groups.filter((g) => g.models.length > 0).map((g) => (
            <optgroup key={g.id} label={g.name}>
              {g.models.map((m) => <option key={m} value={qualify(g.id, m, g.primary)}>{m}</option>)}
            </optgroup>
          ))
        : groups.flatMap((g) => g.models).map((m) => <option key={m} value={m}>{m}</option>)}
      <option value={TYPE_A_NAME}>Type a model name…</option>
    </select>
  )
}

/** A role's picker while one model runs everything. Single-model mode collapses a role onto the main
 *  model unless the role names a model on ANOTHER server, so that is all this offers: "Same as the
 *  main model" (stores "") and the other servers' models, always qualified. */
export function OtherServerPicker({ value, onChange, others, mainId, className }: {
  value: string
  onChange: (v: string) => void
  /** Every server but the main model's own. */
  others: PickerGroup[]
  mainId: string
  className: string
}) {
  const offered = new Set(others.flatMap((g) => g.models.map((m) => qualify(g.id, m, false))))
  const [sid, model] = splitRef(value)
  const stale = () => {
    if (!sid) return `${value} — runs as the main model while one model is on`
    const server = others.find((g) => g.id === sid)
    if (server) return `${model} — not listed by ${server.name}`
    if (sid === mainId) return `${model} on ${sid} — runs as the main model while one model is on`
    return `${model} on ${sid} (missing server)`
  }
  return (
    <select className={className} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Same as the main model</option>
      {value && !offered.has(value) && <option value={value}>{stale()}</option>}
      {others.filter((g) => g.models.length > 0).map((g) => (
        <optgroup key={g.id} label={g.name}>
          {g.models.map((m) => <option key={m} value={qualify(g.id, m, false)}>{m}</option>)}
        </optgroup>
      ))}
    </select>
  )
}

/** A stored key field. GET never returns a key — the mask stands in for one — so a stored key shows
 *  as an empty field that says so; typing replaces it, emptying what was typed goes back to the
 *  stored key, and removing it is its own action. Sending the mask back is what keeps the key. */
export function KeyInput({ value, isSet, onChange, onRemove, placeholder, ariaLabel }: {
  value: string
  isSet: boolean
  onChange: (v: string) => void
  onRemove: () => void
  placeholder: string
  ariaLabel?: string
}) {
  const stored = value === KEY_MASK
  return (
    <>
      <input
        type="password"
        autoComplete="new-password"
        aria-label={ariaLabel}
        className={`${INPUT} w-full px-2 py-1.5`}
        value={stored ? '' : value}
        placeholder={stored ? 'stored — type to replace' : placeholder}
        onChange={(e) => onChange(e.target.value === '' && isSet ? KEY_MASK : e.target.value)}
      />
      {stored && (
        <span className="mt-1 flex items-center gap-2 text-[10px] text-[var(--faint)]">
          A key is stored.
          <button type="button" className="g-press text-[var(--accent)] hover:underline"
                  onClick={(e) => { e.preventDefault(); onRemove() }}>
            Remove key
          </button>
        </span>
      )}
    </>
  )
}

/** How many requests a server takes at once, 1–16. Keeps its own text while typed (like the
 *  skill-archive days), so clearing it to type a new number is not saved as anything. */
export function ParallelField({ value, onChange }: { value: number; onChange: (n: number) => void }) {
  const [draft, setDraft] = useState(String(value))
  useEffect(() => { setDraft(String(value)) }, [value])
  return (
    <label className="block">
      <span className="block text-xs text-[var(--muted)] mb-1">Parallel calls</span>
      <input
        type="number"
        min={PARALLEL_MIN}
        max={PARALLEL_MAX}
        step={1}
        aria-label="Parallel calls"
        className={`${INPUT} w-full md:w-24 px-2 py-1.5`}
        value={draft}
        onChange={(e) => {
          setDraft(e.target.value)
          const n = parseInt(e.target.value, 10)
          if (!Number.isNaN(n)) onChange(clampParallel(n))
        }}
        onBlur={() => setDraft(String(value))}
      />
      <span className="mt-1 block text-[10px] text-[var(--faint)]">
        How many requests this server takes at once — 1 for LM Studio/Ollama; vLLM: its MAX_NUM_SEQS
      </span>
    </label>
  )
}

export type Appearance = { ui_theme?: string; ui_motion?: Motion }

export type ProviderPreset = { id: string; name: string; base_url?: string }

/** The known local servers (LM Studio, Ollama, vLLM, …) — one list for every server row. */
export function ProviderSelect({ presets, onPick }: {
  presets: ProviderPreset[]
  onPick: (preset: ProviderPreset) => void
}) {
  return (
    <select
      aria-label="Provider"
      className={`${INPUT} w-full px-2 py-1.5`}
      onChange={(e) => {
        const preset = presets.find((p) => p.id === e.target.value)
        if (preset) onPick(preset)
      }}
      defaultValue=""
    >
      <option value="" disabled>
        Select a provider…
      </option>
      {presets.map((p) => (
        <option key={p.id} value={p.id}>
          {p.name}
          {p.base_url ? ` (${p.base_url})` : ''}
        </option>
      ))}
    </select>
  )
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="block text-xs text-[var(--muted)] mb-1">{label}</span>
      {children}
    </label>
  )
}

// Learned skills nobody uses are archived after `days` (0 = never). The days field keeps its own
// text while it is being typed, so clearing it to type a new number is not read as "no days" — only
// a whole number of at least one day is saved, and leaving the field shows the window in force again.
// Turning the switch off is how you say never.
export function SkillArchive({ days, onChange }: { days: number; onChange: (days: number) => void }) {
  const on = days > 0
  const [draft, setDraft] = useState(String(days))
  useEffect(() => { setDraft(String(days)) }, [days])
  return (
    <div>
      <label className="flex items-center gap-2 text-sm min-h-[44px] md:min-h-0">
        <input
          type="checkbox"
          className="w-5 h-5 md:w-4 md:h-4 shrink-0"
          checked={on}
          onChange={(e) => onChange(e.target.checked ? 7 : 0)}
        />
        Archive learned skills nobody uses
      </label>
      {on ? (
        <label className="ml-7 md:ml-6 mt-1 flex items-center gap-2 text-xs text-[var(--muted)]">
          after
          <input
            type="number"
            min={1}
            aria-label="Days unused before a learned skill is archived"
            className={`${INPUT} w-20 px-2 py-2 min-h-[44px] md:min-h-0 md:py-1`}
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value)
              const n = parseInt(e.target.value, 10)
              if (n > 0) onChange(n)
            }}
            onBlur={() => setDraft(String(days))}
          />
          days unused — an archived skill stays in Knowledge and can be restored
        </label>
      ) : (
        <p className="ml-7 md:ml-6 text-xs text-[var(--faint)]">Learned skills are kept however long they go unused.</p>
      )}
    </div>
  )
}
