import { useEffect, useId, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { useShallow } from 'zustand/react/shallow'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
import type { BillRow } from '../lib/events'
import { api, type BehaviourEntry, type PluginEntry, type SpokenBehaviour } from '../lib/api'
import { useGlobalStats } from '../store/globalStats'
import { useSettings } from '../store/settings'
import { getTheme } from '../themes'
import { Icon } from './Icon'
import { ConnectionBadge } from './ConnectionBadge'
import { SourceControlBar } from './SourceControlBar'
import { useReturnFocus } from './useReturnFocus'

// The status bar is the machine's own line at the bottom of the screen (spec §1.4, 26px): run state
// and how long, the context bill as `used / window` and an 8-cell meter, what it has cost, the search
// provider, source control when a repository has something waiting (`⎇ <branch> · N changed`, its
// popover holding what the git strip above this bar used to), the theme. Everything it asserts —
// counts, durations, money — speaks in the system voice (.sys = mono + tabular figures). No emoji:
// the bar is chrome.
const CELLS = 8

/** `mm:ss`, or `h:mm:ss` past the hour. */
function clock(ms: number): string {
  const t = Math.max(0, Math.floor(ms / 1000))
  const h = Math.floor(t / 3600)
  const m = Math.floor((t % 3600) / 60)
  const sec = t % 60
  const two = (n: number) => String(n).padStart(2, '0')
  return h ? `${h}:${two(m)}:${two(sec)}` : `${two(m)}:${two(sec)}`
}

/** The theme on screen, as <html data-theme> says — whoever wrote it (applyTheme). */
function useThemeName(): string {
  const read = () => getTheme(document.documentElement.getAttribute('data-theme')).name.toLowerCase()
  const [name, setName] = useState(read)
  useEffect(() => {
    const mo = new MutationObserver(() => setName(read()))
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    return () => mo.disconnect()
  }, [])
  return name
}

/** Ticks once a second while `on` — only the bar re-renders, and only while something runs. */
function useNow(on: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!on) return
    setNow(Date.now())
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [on])
  return on ? now : 0
}

export function StatusBar({ sessionId, projectId = null }: { sessionId: string | null; projectId?: string | null }) {
  // Only the fields the bar shows, compared shallowly: the slice as a whole changes on every
  // streamed token (its draft), and the bar has no reason to re-render for one.
  const { used, limit, budget, peak, resting, contextLabel, bill, spoken, tokensIn, tokensOut, running, loopProgress, workingSince, operating } =
    useSessionState(useShallow((s) => {
      const x = (sessionId ? s.slices[sessionId] : undefined) ?? EMPTY_SLICE
      return {
        used: x.used, limit: x.limit, budget: x.budget, peak: x.peak, resting: x.resting,
        contextLabel: x.contextLabel, bill: x.bill, spoken: x.spoken,
        tokensIn: x.tokensIn, tokensOut: x.tokensOut, running: x.running, loopProgress: x.loopProgress,
        workingSince: x.workingSince, operating: x.operating,
      }
    }))
  const since = workingSince ?? 0
  const gIn = useGlobalStats((s) => s.tokensIn)
  const gOut = useGlobalStats((s) => s.tokensOut)
  const search = useSettings((s) => s.settings.search_provider) || 'browser'
  const theme = useThemeName()
  const now = useNow(running && since > 0)
  // Measured against the budget when the model has one: a 1M window that is meant to be used to 300k
  // read 4% full at a size that already costs minutes on a cold read.
  const denom = budget > 0 && (!limit || budget < limit) ? budget : limit
  const pct = denom ? Math.min(100, Math.round((used / denom) * 100)) : 0
  const lit = denom && used > 0 ? Math.min(CELLS, Math.max(1, Math.round((used / denom) * CELLS))) : 0
  const meterTitle = [
    resting ? 'resting: what the next run starts with' : 'live: this run now',
    peak > 0 ? "peak: this run's largest prompt" : '',
    denom !== limit && limit ? `budget ${denom.toLocaleString()} of a ${limit.toLocaleString()} window` : '',
  ].filter(Boolean).join(' · ')
  const warn = pct >= 85
  const totalTokens = tokensIn + tokensOut
  // What this would have cost on a mid-tier cloud model (≈ Claude Sonnet: $3/M in, $15/M out).
  const cost = (i: number, o: number) => (i * 3 + o * 15) / 1_000_000
  const costSaved = cost(tokensIn, tokensOut)
  const globalSaved = cost(gIn, gOut)
  const fmtCost = (c: number) => (c < 0.01 ? '<$0.01' : `$${c.toFixed(2)}`)

  return (
    <footer
      // No overflow on the bar or on anything around the context bill: its dialog opens upward
      // (absolute bottom-full) and any clipping ancestor would cut it off at the bar's top edge.
      // Narrow screens drop the low-priority items (total, search, theme) instead of scrolling.
      className="g-boot h-[26px] shrink-0 flex items-center gap-[18px] px-3.5 text-[11px] text-[var(--faint)] bg-[var(--sidebar)] border-t border-[var(--border)] whitespace-nowrap"
      style={{ '--g-delay': '240ms' } as CSSProperties}
    >
      <ConnectionBadge />
      {/* Working/idle — the employee's presence light, and for how long it has been at it. */}
      <span
        data-testid="run-state"
        className="flex items-center gap-1.5"
        title={running ? 'Model is working' : 'Idle — waiting for you'}
      >
        {running ? (
          <>
            <span className="g-pulse block w-[7px] h-[7px] bg-[var(--accent)]" aria-hidden="true" />
            <span className="sys text-[var(--accent)]">{since > 0 ? `running ${clock(now - since)}` : 'running'}</span>
          </>
        ) : (
          <>
            <span className="block w-[7px] h-[7px] border border-[var(--faint)]" aria-hidden="true" />
            <span className="sys">idle</span>
          </>
        )}
      </span>
      {/* Computer use: shown only while a driver session for this app is live in this conversation
          (computer_status), cleared on done, Stop, error and the end of the run. The dot is text,
          not an emoji: the bar is chrome. Kept whole on narrow screens — it says Glyph is acting
          on your Mac. */}
      {operating && (
        <span
          data-testid="operating"
          className="sys shrink-0 text-[var(--warn)]"
          title={`Glyph is operating ${operating} on this Mac, in the background — Stop halts it`}
        >
          {`● operating ${operating}`}
        </span>
      )}
      <span className="flex items-center gap-2">
        <span>context</span>
        {contextLabel && (
          <span className="sys bg-[var(--accent-soft)] text-[var(--accent-2)] px-1.5 text-[10px]" title="Deep research runs in phases — each sub-question has its own context window, so the bar resets between phases.">
            {contextLabel}
          </span>
        )}
        {limit === 0 ? (
          <span>—</span>
        ) : (
          <ContextBill bill={bill} spoken={spoken ?? []} sessionId={sessionId}>
            <span className="sys text-[var(--muted)]">
              {`${resting ? 'resting ' : ''}${used.toLocaleString()} / ${denom.toLocaleString()}`}
            </span>
            {peak > 0 && <span className="sys text-[var(--muted)]">{`peak ${peak.toLocaleString()}`}</span>}
            {/* spans, not divs: with a bill this sits inside a <button>, which takes phrasing content only */}
            <span className="flex gap-[2px]" aria-hidden="true" data-testid="ctx-cells" title={meterTitle}>
              {Array.from({ length: CELLS }, (_, i) => (
                <span
                  key={i}
                  data-testid="ctx-cell"
                  data-on={String(i < lit)}
                  className={`block w-2 h-2 ${i < lit ? (warn ? 'bg-[var(--danger)]' : 'bg-[var(--accent)]') : 'bg-[var(--border)]'}`}
                />
              ))}
            </span>
            <span className={`sys ${warn ? 'text-[var(--danger)]' : ''}`}>{pct}%</span>
          </ContextBill>
        )}
      </span>
      {totalTokens > 0 && (
        <span
          className="flex items-center gap-1.5"
          title={`Estimate — ${tokensIn.toLocaleString()} in / ${tokensOut.toLocaleString()} out tokens this session. "Saved" = what it would have cost on a cloud model (~$3/$15 per million tokens) — locally it's free.`}
        >
          <span>tokens</span>
          <span className="sys text-[var(--muted)]">{totalTokens.toLocaleString()}</span>
          <span className="sys text-[var(--accent-2)]">~{fmtCost(costSaved)} saved</span>
        </span>
      )}
      {globalSaved > 0 && (
        <span className="hidden md:inline" title={`Total across ALL sessions: ${(gIn + gOut).toLocaleString()} tokens — estimated ${fmtCost(globalSaved)} saved vs. a cloud model.`}>
          total <span className="sys text-[var(--accent-2)]">~{fmtCost(globalSaved)}</span>
        </span>
      )}
      {/* Loop circuit-breaker indicator */}
      {loopProgress && loopProgress.count > 0 && (
        <span
          data-testid="status-loop-chip"
          className={`sys px-1.5 text-[10px] font-semibold ${loopProgress.count >= loopProgress.limit ? 'bg-[var(--danger-bg)] text-[var(--danger)]' : 'bg-[var(--warn-bg)] text-[var(--warn)]'}`}
          title="Loop circuit-breaker: consecutive turns with no progress"
        >
          {loopProgress.count >= loopProgress.limit
            ? 'loop halted'
            : `loop ${loopProgress.count}/${loopProgress.limit}`}
        </span>
      )}
      <span data-testid="search-provider" className="hidden md:inline" title="The web search provider asked first (Settings)">
        search <span className="text-[var(--muted)]">{search}</span>
      </span>
      <span className="flex-1" />
      {/* Right-aligned, so its popover (anchored right) opens into the screen on a phone too. */}
      <SourceControlBar projectId={projectId} />
      <span data-testid="theme-name" className="hidden md:inline" title="Theme">{theme}</span>
    </footer>
  )
}

// The meter says how full the window is; the bill says what the turn is paying for. Its rows are
// the backend's uncalibrated chars/4 estimate (agent/manifest.py) while the meter is calibrated or
// the server's own count, so the rows do NOT add up to the meter's number — each is shown as a
// share of the bill's own total, and that total is labelled an estimate.
const TOOL_PREFIX = 'tools:'

function share(tokens: number, total: number): string {
  if (!total || !tokens) return '0%'
  const p = (tokens / total) * 100
  return p < 1 ? '<1%' : `${Math.round(p)}%`
}

function ContextBill({ bill, spoken, sessionId, children }: { bill: BillRow[]; spoken: SpokenBehaviour[]; sessionId: string | null; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  const [toolsOpen, setToolsOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)

  // Click-away and Escape close it, as they do every other popover in the app.
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false) }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [open])

  // Into the bill when it opens, as the git popover beside it does: from the keyboard, the person
  // would otherwise Tab across the whole screen to reach what they just asked for.
  const popRef = useRef<HTMLDivElement>(null)
  useEffect(() => { if (open) popRef.current?.focus() }, [open])
  // …and back to the meter when it closes.
  const triggerRef = useRef<HTMLButtonElement>(null)
  useReturnFocus(open, triggerRef)

  // No bill (a window no run itemised): the meter is just the meter.
  if (!bill.length) return <>{children}</>

  const total = bill.reduce((n, r) => n + r.tokens, 0)
  const tools = bill.filter((r) => r.name.startsWith(TOOL_PREFIX))
    .map((r) => ({ name: r.name.slice(TOOL_PREFIX.length), tokens: r.tokens }))
    .sort((a, b) => b.tokens - a.tokens)
  const toolsTotal = tools.reduce((n, r) => n + r.tokens, 0)
  const rows: { name: string; tokens: number; tools?: boolean }[] =
    bill.filter((r) => !r.name.startsWith(TOOL_PREFIX)).map((r) => ({ name: r.name, tokens: r.tokens }))
  if (tools.length) rows.push({ name: 'tools', tokens: toolsTotal, tools: true })
  rows.sort((a, b) => b.tokens - a.tokens)

  const label = 'What this prompt is made of'
  return (
    <div ref={ref} className="relative flex items-center">
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-label={label}
        title={`${label} — click for the bill`}
        className="flex items-center gap-3 rounded px-1 -mx-1 hover:bg-[var(--accent-soft)]"
      >
        {children}
      </button>
      {open && (
        <div
          ref={popRef}
          tabIndex={-1}
          role="dialog"
          aria-label={label}
          className="g-glitch-in absolute bottom-full left-0 mb-1 z-20 w-72 border border-[var(--border-soft)] bg-[var(--panel)] p-2 outline-none"
        >
          <div className="eyebrow px-1 pb-1.5">{label}</div>
          <ul className="flex flex-col">
            {rows.map((r) => (
              <li key={r.name} data-testid="bill-row" data-name={r.name}>
                {r.tools ? (
                  <button
                    type="button"
                    onClick={() => setToolsOpen((o) => !o)}
                    aria-expanded={toolsOpen}
                    className="w-full flex items-center gap-2 rounded px-1 py-0.5 text-left hover:bg-[var(--accent-soft)]"
                  >
                    <span aria-hidden className="w-[10px] text-[var(--faint)]">{toolsOpen ? '▾' : '▸'}</span>
                    <span className="flex-1 truncate text-[var(--text)]">{`tools (${tools.length})`}</span>
                    <span className="sys w-9 text-right text-[var(--faint)]">{share(r.tokens, total)}</span>
                    <span className="sys w-12 text-right text-[var(--text)]">{r.tokens.toLocaleString()}</span>
                  </button>
                ) : (
                  <div className="flex items-center gap-2 px-1 py-0.5">
                    <span className="w-[10px]" />
                    <span className="flex-1 truncate text-[var(--text)]">{r.name}</span>
                    <span className="sys w-9 text-right text-[var(--faint)]">{share(r.tokens, total)}</span>
                    <span className="sys w-12 text-right text-[var(--text)]">{r.tokens.toLocaleString()}</span>
                  </div>
                )}
                {r.tools && toolsOpen && (
                  <ul className="flex flex-col pl-5">
                    {tools.map((t) => (
                      <li key={t.name} data-testid="bill-tool" data-name={t.name}
                          className="flex items-center gap-2 px-1 py-0.5 text-[var(--muted)]">
                        <span className="sys flex-1 truncate">{t.name}</span>
                        <span className="sys w-9 text-right text-[var(--faint)]">{share(t.tokens, total)}</span>
                        <span className="sys w-12 text-right">{t.tokens.toLocaleString()}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
          <div className="mt-1.5 pt-1.5 border-t border-[var(--border-soft)] px-1 text-[10px] text-[var(--faint)] leading-snug">
            <div className="sys text-[var(--muted)]">≈ {total.toLocaleString()} tokens (estimate)</div>
            Shares of this estimate. The meter's number is measured, so the two will differ.
          </div>
          <Behaviours spoken={spoken} />
          <Plugins sessionId={sessionId} open={open} />
        </div>
      )}
    </div>
  )
}

// The rules Glyph adds to a conversation (backend agent/behaviours.py). Which of them spoke this
// run, at what they actually cost — and, collapsed beneath, every one of them with its price and
// whether the bundle in force carries it. The bundle is the one the SERVER's runs use, as the
// listing names it — not one worked out here from the browser's copy of the settings.
function Behaviours({ spoken }: { spoken: SpokenBehaviour[] }) {
  const [open, setOpen] = useState(false)
  const [read, setRead] = useState<{ bundle?: string; rows?: BehaviourEntry[]; error?: string } | null>(null)
  const [shown, setShown] = useState<string | null>(null)
  const listId = useId()

  // Read each time it is opened: the server's bundle can change between two looks.
  useEffect(() => {
    if (!open) return
    let alive = true
    setRead(null)
    api.behaviours()
      .then((r) => { if (alive) setRead({ bundle: r?.bundle, rows: Array.isArray(r?.rows) ? r.rows : [] }) })
      .catch((e) => { if (alive) setRead({ error: String((e as Error)?.message || e) }) })
    return () => { alive = false }
  }, [open])

  return (
    <div className="mt-1.5 pt-1.5 border-t border-[var(--border-soft)]">
      <div className="eyebrow px-1 pb-1">Behaviours</div>
      {spoken.length ? (
        <ul className="flex flex-col">
          {spoken.map((b) => (
            <li key={b.name} data-testid="spoken-row" data-name={b.name}
                className="flex items-center gap-2 px-1 py-0.5">
              <span className="w-[10px]" />
              <span className="sys flex-1 truncate text-[var(--text)]">{b.name}</span>
              <span className="sys w-9 text-right text-[var(--faint)]">{`×${b.count}`}</span>
              <span className="sys w-12 text-right text-[var(--text)]">{b.tokens.toLocaleString()}</span>
            </li>
          ))}
        </ul>
      ) : (
        <div className="px-1 py-0.5 text-[var(--faint)]">None spoke this run.</div>
      )}
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-controls={listId}
        className="mt-0.5 w-full flex items-center gap-2 rounded px-1 py-0.5 text-left hover:bg-[var(--accent-soft)]"
      >
        <span aria-hidden className="w-[10px] text-[var(--faint)]">{open ? '▾' : '▸'}</span>
        <span className="flex-1 truncate text-[var(--muted)]">Every behaviour</span>
        {read?.bundle && <span className="sys text-[var(--faint)]">{`${read.bundle} bundle`}</span>}
      </button>
      <div id={listId}>
        {open && (
          read?.error ? (
            <div className="px-1 py-0.5 pl-5 text-[var(--danger)]">The catalogue could not be read — {read.error}.</div>
          ) : !read?.rows ? (
            <div className="px-1 py-0.5 pl-5 text-[var(--faint)]">Reading…</div>
          ) : (
            <ul className="flex flex-col pl-5 max-h-48 overflow-y-auto">
              {read.rows.map((b) => {
                const expanded = shown === b.name
                return (
                  <li key={b.name} data-testid="catalogue-row" data-name={b.name} data-active={String(b.active)}
                      className={b.active ? 'text-[var(--muted)]' : 'text-[var(--faint)]'}>
                    {/* The row opens what the behaviour is for and when not to have it — reachable
                        by keyboard and screen reader, not only as a hover title. */}
                    <button type="button" onClick={() => setShown(expanded ? null : b.name)}
                            aria-expanded={expanded}
                            className="w-full flex items-center gap-2 rounded px-1 py-0.5 text-left hover:bg-[var(--accent-soft)]">
                      <span className={`sys flex-1 truncate ${b.active ? '' : 'line-through'}`}>{b.name}</span>
                      {!b.active && <span className="sr-only">(not in this bundle)</span>}
                      {b.required && <span className="sys text-[10px] text-[var(--faint)]">required</span>}
                      <span className="sys w-14 text-right">{b.dynamic ? `from ${b.cost}` : b.cost.toLocaleString()}</span>
                    </button>
                    {expanded && (
                      <div className="px-1 pb-1 text-[10px] leading-snug text-[var(--muted)]">
                        <div>{b.purpose}</div>
                        {b.avoid_when && <div className="mt-0.5 text-[var(--faint)]">Not when: {b.avoid_when}</div>}
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
          )
        )}
        {open && read?.rows && (
          <div className="px-1 pt-1 text-[10px] text-[var(--faint)] leading-snug">
            Tokens each adds when it speaks; "from N" adds at least N, plus what it says about this
            run. Struck through: this bundle does not carry it.
          </div>
        )}
      </div>
    </div>
  )
}

// The capabilities Glyph composes a run from (backend glyph/plugins, docs/harness.md "Behaviours
// and plugins"): "off means absent" for a behaviour, and the same law for a plugin — this is where
// every plugin shows its price. Active ones first, priced per turn; inactive ones dimmed with the
// plain-words reason the listing already computed — visible text, not a hover-only title, so it
// reaches a screen reader and a keyboard the same way the row itself does.
// "≈N tokens per turn" for what it costs while active; "on request ~N" for what fetching an
// on-request tool would add on top — a plugin can have both (github/images/browser are ONLY
// on-request, but nothing stops a future plugin from being both), so this says both rather than
// picking one and silently dropping the other.
function pluginPriceLabel(p: PluginEntry): string {
  const parts: string[] = []
  if (p.price > 0) parts.push(`≈${p.price.toLocaleString()} tokens per turn`)
  if (p.on_request_tools.length) parts.push(`on request ~${p.price_when_fetched.toLocaleString()}`)
  return parts.length ? parts.join(' · ') : '0'
}

function Plugins({ sessionId, open }: { sessionId: string | null; open: boolean }) {
  const [read, setRead] = useState<{ rows?: PluginEntry[]; error?: string } | null>(null)

  // Read each time the bill is opened: a session's evidence (working dir, skills…)
  // can change between two looks, same as the behaviour catalogue beside it.
  useEffect(() => {
    if (!open || !sessionId) return
    let alive = true
    setRead(null)
    api.plugins(sessionId)
      .then((r) => { if (alive) setRead({ rows: Array.isArray(r?.plugins) ? r.plugins : [] }) })
      .catch((e) => { if (alive) setRead({ error: String((e as Error)?.message || e) }) })
    return () => { alive = false }
  }, [open, sessionId])

  if (!sessionId) return null

  const rows = read?.rows
  const active = (rows ?? []).filter((p) => p.active)
  const inactive = (rows ?? []).filter((p) => !p.active)

  return (
    <div className="mt-1.5 pt-1.5 border-t border-[var(--border-soft)]">
      <div className="eyebrow px-1 pb-1">Plugins</div>
      {read?.error ? (
        <div className="px-1 py-0.5 text-[var(--danger)]">The plugins could not be read — {read.error}.</div>
      ) : !rows ? (
        <div className="px-1 py-0.5 text-[var(--faint)]">Reading…</div>
      ) : (
        <ul className="flex flex-col max-h-48 overflow-y-auto">
          {active.map((p) => (
            <li key={p.name} data-testid="plugin-row" data-name={p.name} data-active="true"
                className="flex items-center gap-2 px-1 py-0.5">
              <span className="sys flex-1 truncate text-[var(--text)]">{p.name}</span>
              <span className="sys text-right text-[10px] text-[var(--muted)]">
                {pluginPriceLabel(p)}
              </span>
            </li>
          ))}
          {inactive.map((p) => (
            <li key={p.name} data-testid="plugin-row" data-name={p.name} data-active="false"
                className="px-1 py-0.5 text-[var(--faint)]">
              <span className="sys flex-1 truncate line-through">{p.name}</span>
              <div className="text-[10px] leading-snug">Not active: {p.reason}</div>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export function TypingIndicator() {
  return (
    <div className="flex items-center gap-1 text-[var(--muted)] text-sm">
      <Icon name="skills" size={14} className="text-[var(--accent)]" />
      {/* The equalizer every running thing shows (g-eq): square bars, stepped, stopped by the motion
          choice — not Tailwind's round bouncing dots. */}
      <span aria-hidden="true" className="g-eq ml-1 text-[var(--accent)]"><i /><i /><i /></span>
    </div>
  )
}
