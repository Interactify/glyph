import type { Message } from '../store/sessionState'

// How the conversation shows the agent's work (spec 2026-10-16 §3). A turn's steps and narration
// weighed as much as its answer: 23 tool rows and 6 "thought" blocks above three paragraphs. Once an
// answer lands, the work that led to it is one line you can open; while it is still working, its
// steps stay in view, with runs of tool calls grouped into one line each. Nothing is dropped — a
// fold holds every row it replaced (and only replaces two or more) — and nothing but steps and
// narration is ever folded: a sub-agent, a note, an error, the lead's word stay where they were.

export type Burst = {
  kind: 'burst'; key: string; rows: Message[]
  /** the steps still running — several when calls run side by side */
  running: Message[]
  counts: [tool: string, n: number][]; failed: number; ms?: number
}
export type WorkFold = {
  kind: 'work'; key: string; items: (Message | Burst)[]
  steps: number; notes: number; failed: number; ms?: number
}
export type DisplayItem = { kind: 'message'; key: string; m: Message } | Burst | WorkFold

const isWork = (m: Message) => m.role === 'tool' || m.role === 'thought'
const MAX_NAMED = 4

/** First start to last end of the rows, or undefined when none of them says when it happened. */
export function spanMs(rows: readonly Message[]): number | undefined {
  let start = Infinity
  let end = -Infinity
  for (const m of rows) {
    if (m.at == null) continue
    start = Math.min(start, m.at)
    end = Math.max(end, m.at + (m.ms ?? 0))
  }
  return start === Infinity ? undefined : end - start
}

function burstOf(rows: Message[]): Burst {
  const tally = new Map<string, number>()
  let failed = 0
  const running: Message[] = []
  for (const m of rows) {
    const t = m.tool || 'step'
    tally.set(t, (tally.get(t) ?? 0) + 1)
    if (m.status === 'error') failed += 1
    if (m.status === 'running') running.push(m)
  }
  // Map keeps first-appearance order, and sort is stable: ties stay in that order.
  const counts = [...tally.entries()].sort((a, b) => b[1] - a[1]).slice(0, MAX_NAMED)
  return { kind: 'burst', key: `burst:${rows[0].id}`, rows, running, counts, failed, ms: spanMs(rows) }
}

/** Runs of two or more consecutive tool rows become one burst; every other row passes through. */
export function groupBursts(rows: readonly Message[]): (Message | Burst)[] {
  const out: (Message | Burst)[] = []
  let run: Message[] = []
  const flush = () => {
    if (run.length >= 2) out.push(burstOf(run))
    else out.push(...run)
    run = []
  }
  for (const m of rows) {
    if (m.role === 'tool') { run.push(m); continue }
    flush()
    out.push(m)
  }
  flush()
  return out
}

/** How many conversation rows an item stands for: a folded turn of 30 rows is 30, not 1. */
export function rowCount(it: DisplayItem | Message | Burst): number {
  if (!('kind' in it)) return 1
  if (it.kind === 'message') return 1
  if (it.kind === 'burst') return it.rows.length
  return it.items.reduce((n, x) => n + rowCount(x), 0)
}

const asItem = (x: Message | Burst): DisplayItem =>
  'kind' in x && x.kind === 'burst' ? x : { kind: 'message', key: `msg:${(x as Message).id}`, m: x as Message }

/** The conversation's rows as what it shows: messages, tool bursts, and the folded work of every
 *  chunk of a turn that an answer closed. */
export function foldWork(rows: readonly Message[]): DisplayItem[] {
  const out: DisplayItem[] = []
  let chunk: Message[] = []
  // When the chunk began: the message that started its turn, or the answer before it. The steps'
  // own span leaves out every second the model spent thinking between them — "48ms" for a
  // turn that took twenty seconds.
  let began: number | undefined
  // A turn's tail — nothing has answered it yet — stays open.
  const openTail = () => {
    out.push(...groupBursts(chunk).map(asItem))
    chunk = []
  }
  for (const m of rows) {
    if (m.role === 'user') {
      openTail()
      out.push(asItem(m))
      began = m.at
      continue
    }
    if (m.role !== 'assistant') { chunk.push(m); continue }
    const work = chunk.filter(isWork)
    // A fold must save something: one step folded into "· 1 step" is the same one line,
    // with the command it ran hidden behind a click.
    if (work.length < 2) {
      out.push(...chunk.map(asItem))
    } else {
      // The fold sits where its first step was; what was said around the steps keeps its order.
      const first = chunk.indexOf(work[0])
      out.push(...chunk.slice(0, first).map(asItem))
      out.push({
        kind: 'work', key: `work:${work[0].id}`, items: groupBursts(work),
        steps: work.filter((w) => w.role === 'tool').length,
        notes: work.filter((w) => w.role === 'thought').length,
        failed: work.filter((w) => w.status === 'error').length,
        ms: began != null && m.at != null && m.at >= began ? m.at - began : spanMs(work),
      })
      out.push(...chunk.slice(first).filter((x) => !isWork(x)).map(asItem))
    }
    chunk = []
    out.push(asItem(m))
    began = m.at
  }
  openTail()
  return out
}
