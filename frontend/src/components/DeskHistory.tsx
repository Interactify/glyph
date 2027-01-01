import { useEffect, useState, type ReactNode } from 'react'
import { api, type DeskHistoryIssue, type DeskHistoryItem, type DeskHistoryView, type DeskRun, type DeskSetup } from '../lib/api'
import { QUEUED_GLYPH, STATUS_GLYPH, WAITING_GLYPH } from '../lib/status'
import { DESK_PAGE, useDeskPage, type DeskFilter } from '../store/deskPage'
import { BUSY, clock, markOf, since, stateWords, waitsForSetup } from './DeskStatus'
import { EmptyState } from './EmptyState'
import { StatusGlyph } from './StatusGlyph'
import { Button, Pill, SectionHeader } from './ui'

// Everything the issue desk has made for the project, newest first: each issue unfolds into the hunt
// that found it, its fixes and tests, and the merge, and every one of them opens the run behind it.
// Until it was here, an issue left the tab the moment it was finished.

const POLL_MS = 20_000
const FILTERS: { id: DeskFilter; label: string; none: string }[] = [
  { id: 'all', label: 'All', none: 'Nothing yet' },
  { id: 'now', label: 'In progress', none: 'Nothing is in progress' },
  { id: 'you', label: 'Needs you', none: 'Nothing waits for you' },
  { id: 'merged', label: 'Merged', none: 'Nothing is merged yet' },
  { id: 'hunt', label: 'Bug hunts', none: 'No bug hunts yet' },
]

// Busy with no model run: Glyph itself sets up the copy, runs the tests or merges.
const BETWEEN = ' — Glyph prepares or checks it'

type Open = (sessionId: string) => void
const keyOf = (i: DeskHistoryItem) => (i.type === 'issue' ? `${i.slug}#${i.number}` : i.runs[0].id)
const matches = (i: DeskHistoryItem, f: DeskFilter) =>
  f === 'all' || (f === 'hunt' ? i.type === 'hunt' : i.type === 'issue' && i.group === f)
const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString()

function dayOf(seconds: number): string {
  const d = new Date(seconds * 1000)
  const yesterday = new Date()
  yesterday.setDate(yesterday.getDate() - 1)
  if (sameDay(d, new Date())) return 'Today'
  if (sameDay(d, yesterday)) return 'Yesterday'
  return d.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' })
}

/** The time, and the day when it was not today. */
function stamp(seconds: number | null): string {
  if (!seconds) return ''
  const d = new Date(seconds * 1000)
  return sameDay(d, new Date()) ? clock(seconds)
    : `${d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })} ${clock(seconds)}`
}

function lasted(r: DeskRun): string {
  if (r.live) return ` · running${r.started ? ` · ${since(r.started)}` : ''}`
  return r.started && r.ended ? ` · ${Math.max(1, Math.round((r.ended - r.started) / 60))} min` : ''
}

const size = (i: DeskHistoryIssue) => (i.added == null || i.deleted == null ? '' : ` · +${i.added} −${i.deleted}`)

export function DeskHistory({ projectId, onOpenSession, onSettings, setup = {} }: {
  projectId: string; onOpenSession?: (projectId: string, sessionId: string) => void
  onSettings?: () => void
  /** Each repository's setup, which its fixes may be waiting for. */
  setup?: Record<string, DeskSetup['state'] | undefined>
}) {
  const { filter, open, limit } = useDeskPage((s) => s.pages[projectId]) ?? DESK_PAGE
  const set = useDeskPage((s) => s.set)
  const [got, setGot] = useState<{ project: string; view: DeskHistoryView } | null>(null)
  const [unreachable, setUnreachable] = useState(false)
  useEffect(() => {
    let live = true
    const load = () => {
      Promise.resolve().then(() => api.getDeskHistory(projectId, limit))
        .then((view) => { if (live && view?.ok) { setGot({ project: projectId, view }); setUnreachable(false) } })
        .catch(() => { if (live) setUnreachable(true) })
    }
    load()
    const id = setInterval(load, POLL_MS)
    return () => { live = false; clearInterval(id) }
  }, [projectId, limit])
  const view = got?.project === projectId ? got.view : null       // never another project's
  const warning = unreachable && <div className="text-xs text-[var(--warn)]">Glyph did not answer — this may be out of date.</div>
  if (!view) return warning || null
  if (view.items.length === 0 && !Object.values(view.totals).some(Boolean)) {
    return (
      <EmptyState title="The issue desk has not worked here yet"
                  hint="Choose for each repository whether Glyph investigates its issues, fixes them, or also looks for bugs itself."
                  action={onSettings && <Button variant="subtle" onClick={onSettings}>Open settings</Button>} />
    )
  }
  const openRun: Open | undefined = onOpenSession && ((sid) => onOpenSession(projectId, sid))
  const shown = view.items.filter((i) => matches(i, filter))
  const days: { day: string; items: DeskHistoryItem[] }[] = []
  for (const item of shown) {
    const day = dayOf(item.at)
    if (days[days.length - 1]?.day !== day) days.push({ day, items: [] })
    days[days.length - 1].items.push(item)
  }
  const manyRepos = new Set(view.items.map((i) => i.slug)).size > 1
  const { found, merged, now, you } = view.totals
  return (
    <section className="space-y-4" data-desk-history="">
      {warning}
      <dl aria-label="Totals" className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {([['Found by Glyph', found], ['Merged', merged], ['In progress', now], ['Needs you', you]] as const).map(([word, n]) => (
          <div key={word} className="rounded-lg border border-[var(--border)] bg-[var(--panel)] px-3 py-2">
            <dt className="text-[11px] text-[var(--muted)]">{word}</dt>
            <dd className={`text-xl ${word === 'Needs you' && n > 0 ? 'text-[var(--warn)]' : 'text-[var(--text)]'}`}>{n}</dd>
          </div>
        ))}
      </dl>
      <RightNow items={view.items} openRun={openRun} />
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Show">
        {FILTERS.map((f) => (
          <Pill key={f.id} active={filter === f.id} onClick={() => set(projectId, { filter: f.id })}>{f.label}</Pill>
        ))}
      </div>
      {shown.length === 0 && <EmptyState title={FILTERS.find((f) => f.id === filter)!.none} />}
      {days.map(({ day, items }) => (
        <div key={day} className="space-y-1">
          <SectionHeader as="h2">{day}</SectionHeader>
          {items.map((i) => (
            <Row key={keyOf(i)} item={i} repo={manyRepos ? i.slug.split('__').slice(1).join('__') || i.slug : ''}
                 open={!!open[keyOf(i)]} setup={setup[i.slug]} openRun={openRun}
                 toggle={() => set(projectId, { open: { ...open, [keyOf(i)]: !open[keyOf(i)] } })} />
          ))}
        </div>
      ))}
      {view.more > 0 && (
        <Button variant="subtle" onClick={() => set(projectId, { limit: limit + 100 })}>Show older ({view.more})</Button>
      )}
    </section>
  )
}

// The issues a run or the desk itself is busy with, and a bug hunt under way. A setup under way has its
// own line in DeskStatus.
function RightNow({ items, openRun }: { items: DeskHistoryItem[]; openRun?: Open }) {
  const busy = items.filter((i) => (i.type === 'issue' ? i.group === 'now' && BUSY.has(i.state) : i.type === 'hunt' && i.runs[0].live))
  if (busy.length === 0) return null
  return (
    <div aria-label="Right now" role="group" className="space-y-1">
      {busy.map((i) => {
        const run = i.runs.find((r) => r.live)
        const words = i.type === 'issue'
          ? `#${i.number} · ${stateWords(i.state, i.mode)}${run ? '' : BETWEEN}`
          : `Hunting for bugs${i.area ? ` in ${i.area}` : ''}`
        const from = run?.started ?? (i.type === 'issue' ? i.since : null)
        return (
          <div key={keyOf(i)} className="flex items-center gap-2 rounded-lg border border-[var(--accent)] bg-[var(--panel)] px-3 py-2 text-[13px]">
            <StatusGlyph mark={STATUS_GLYPH.running} />
            <span className="min-w-0 truncate">{words}{from ? ` · ${since(from)}` : ''}</span>
            {run && openRun && <Button variant="subtle" className="ml-auto shrink-0" onClick={() => openRun(run.id)}>Watch</Button>}
          </div>
        )
      })}
    </div>
  )
}

function Row({ item, repo, open, setup, openRun, toggle }: {
  item: DeskHistoryItem; repo: string; open: boolean; setup?: DeskSetup['state']; openRun?: Open; toggle: () => void
}) {
  const { mark, title, words, tone } = summary(item, setup)
  return (
    <div data-desk-row="" className="rounded-md border border-[var(--border)] bg-[var(--panel)]">
      <button type="button" aria-expanded={open} onClick={toggle}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] hover:text-[var(--accent)]">
        <StatusGlyph mark={mark} className="w-3 text-center" />
        <span className="min-w-0 truncate" title={title}>{title}</span>
        {repo && <span className="shrink-0 text-[11px] text-[var(--faint)]">{repo}</span>}
        <span className={`ml-auto shrink-0 text-xs ${tone}`}>{words}</span>
        <span aria-hidden="true" className="shrink-0 text-[var(--faint)]">{open ? '▾' : '▸'}</span>
      </button>
      {open && (item.type === 'issue'
        ? <IssueSteps i={item} setup={setup} openRun={openRun} />
        : <ol aria-label={`${title}, step by step`} className="px-3 pb-2"><RunStep r={item.runs[0]} word={item.type === 'hunt' ? 'Bug hunt' : 'Setup'} openRun={openRun} /></ol>)}
    </div>
  )
}

function summary(i: DeskHistoryItem, setup?: DeskSetup['state']) {
  const muted = 'text-[var(--muted)]'
  if (i.type !== 'issue') {
    const r = i.runs[0]
    const mark = r.live ? STATUS_GLYPH.running : r.outcome === 'none' ? STATUS_GLYPH.stopped : STATUS_GLYPH.done
    if (i.type === 'setup') return { mark, title: 'Setup of the repository', words: lasted(r).slice(3), tone: muted }
    const filed = i.filed.length ? `filed ${i.filed.map((n) => `#${n}`).join(', ')}` : r.outcome === 'none' ? 'no result' : 'filed nothing'
    return { mark, title: `Bug hunt${i.area ? ` in ${i.area}` : ''}`, words: r.live ? 'hunting' : filed, tone: muted }
  }
  const title = `#${i.number} ${i.title}`.trim()
  if (i.group === 'merged') {
    return { mark: STATUS_GLYPH.done, title, tone: 'text-[var(--success)]',
      words: (i.state === 'closed' ? 'merged' : stateWords(i.state, i.mode)) + size(i) }
  }
  if (i.group === 'closed') return { mark: WAITING_GLYPH, title, words: 'closed', tone: muted }
  if (i.group === 'off') return { mark: WAITING_GLYPH, title, words: 'left — the desk is off here', tone: muted }
  return { mark: markOf(i.state), title, words: nowWords(i, setup),
    tone: i.group === 'you' ? 'text-[var(--warn)]' : BUSY.has(i.state) ? 'text-[var(--accent)]' : muted }
}

function nowWords(i: DeskHistoryIssue, setup?: DeskSetup['state']): string {
  if (waitsForSetup(i.state, setup)) return `${i.state === 'queued' ? 'queued' : 'fix queued'} — waits for the setup`
  // The row stays short; the whole sentence is in the steps.
  return i.group === 'you' ? 'needs you' : stateWords(i.state, i.mode)
}

const TEST_WORDS: Record<string, string> = { passed: 'Test passed', problems: 'Test found problems', none: 'Test gave no result', '': 'Test' }

function IssueSteps({ i, setup, openRun }: { i: DeskHistoryIssue; setup?: DeskSetup['state']; openRun?: Open }) {
  let tries = 0
  return (
    <ol aria-label={`#${i.number}, step by step`} className="px-3 pb-2">
      <Step mark={WAITING_GLYPH} when={i.opened_at}
            action={<>{i.found_in && openRun && <Link label="Open the bug hunt" onClick={() => openRun(i.found_in)}>Open</Link>}
              <Out href={i.url} label={`Open #${i.number} on GitHub`} /></>}>
        {i.found_in ? 'Found in a bug hunt' : i.found ? 'Found by Glyph' : 'Opened on GitHub'}
      </Step>
      {i.runs.map((r) => {
        if (r.kind === 'fix') tries += 1
        const word = r.kind === 'test_pr' ? TEST_WORDS[r.outcome] : r.kind === 'investigate' ? 'Investigation'
          : tries > 1 ? `Fix, try ${tries}` : 'Fix'
        return <RunStep key={r.id} r={r} word={word} openRun={openRun} />
      })}
      {i.group === 'merged' ? (
        <Step mark={STATUS_GLYPH.done} when={i.merged_at} action={i.pr_url && <Out href={i.pr_url} label={`Open PR #${i.pr_number} on GitHub`} />}>
          Merged{i.branch && ` to ${i.branch}`}{i.pr_number ? ` in #${i.pr_number}` : ''}{size(i)}
          {i.state !== 'closed' && i.state !== 'shipped' && ` · ${stateWords(i.state, i.mode)}`}
        </Step>
      ) : !i.runs.some((r) => r.live) && (
        <Step mark={i.group === 'now' ? markOf(i.state) : i.state === 'stopped' ? STATUS_GLYPH.stopped : QUEUED_GLYPH} when={i.since}
              action={i.pr_url && <Out href={i.pr_url} label={`Open PR #${i.pr_number} on GitHub`} />} text={i.stopped_why}>
          {i.group === 'closed' ? 'Closed without a merge Glyph knows of' : i.group === 'off' ? 'Left here — the desk is off for this repository'
            : waitsForSetup(i.state, setup) ? 'Waits for the setup' : capital(stateWords(i.state, i.mode)) + (BUSY.has(i.state) ? BETWEEN : '')}
        </Step>
      )}
    </ol>
  )
}

const capital = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

function RunStep({ r, word, openRun }: { r: DeskRun; word: string; openRun?: Open }) {
  const mark = r.live ? STATUS_GLYPH.running : r.outcome === 'problems' ? STATUS_GLYPH.error
    : r.outcome === 'none' ? STATUS_GLYPH.stopped : STATUS_GLYPH.done
  const what = r.kind === 'test_pr' ? 'test' : r.kind === 'hunt' ? 'bug hunt' : r.kind === 'investigate' ? 'investigation' : r.kind
  return (
    <Step mark={mark} when={r.started} text={r.text}
          action={openRun && <Link label={`Open the ${what} from ${stamp(r.started)}`} onClick={() => openRun(r.id)}>{r.live ? 'Watch' : 'Open'}</Link>}>
      {word}{r.kind !== 'test_pr' && r.outcome === 'none' && ' gave no result'}{lasted(r)}
    </Step>
  )
}

function Step({ mark, when, text, action, children }: {
  mark: { glyph: string; label: string; cls: string }; when: number | null; text?: string; action?: ReactNode; children: ReactNode
}) {
  return (
    <li className="flex items-start gap-2 border-t border-[var(--border)] py-1.5 text-xs">
      <StatusGlyph mark={mark} className="w-3 text-center" />
      <span className="w-[48px] shrink-0 sm:w-[96px] text-[var(--faint)]">{stamp(when)}</span>
      <span className="min-w-0 flex-1">
        <span className="text-[var(--text)]">{children}</span>
        {text && <span className="block text-[var(--muted)]">{text}</span>}
      </span>
      <span className="flex shrink-0 gap-3">{action}</span>
    </li>
  )
}

function Link({ label, onClick, children }: { label: string; onClick: () => void; children: ReactNode }) {
  return <button type="button" aria-label={label} className="text-[var(--accent)] hover:underline" onClick={onClick}>{children}</button>
}

function Out({ href, label }: { href: string; label: string }) {
  return <a href={href} target="_blank" rel="noreferrer" aria-label={label} className="text-[var(--faint)] hover:text-[var(--accent)]">GitHub ↗</a>
}
