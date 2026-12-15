/**
 * A sub-agent's thread as a list of rows: what the server has written, plus what this tab has seen
 * live and the server has not written yet.
 *
 * The server writes a sub-agent's steps at boundaries — the end of a task, a screenshot, the end of
 * the sub-agent — so for most of a run its thread is empty or partial. The rows this tab saw live
 * carry everything too (the command and the whole result), and used to be thrown away down to a tool
 * name and "exit 0", which is why a working sub-agent's steps could not be opened. And once the
 * server had ANY rows they replaced the live ones outright, so one mid-run screenshot hid every later
 * step until the next boundary. Both copies name a step by the same tool-call id; they are merged on it.
 */
import { dbTimeMs, type ActivityRow } from '../store/sessionState'
import type { ActionStatus } from './actionView'
import type { ToolActionData } from '../components/ToolAction'

export type ThreadItem = {
  kind?: string; id?: string; session_id?: string
  tool?: string; args_json?: string | null; result_json?: string | null
  /** A live row carries its result as the object it arrived as. */
  result?: Record<string, unknown>
  ok?: number; status?: ActionStatus
  summary?: string | null; ms?: number | null; has_screenshot?: number; has_video?: number
  role?: string; content?: string | null; reasoning?: string | null
  at?: string | null
  /** A live row's time, already epoch ms. */
  atMs?: number
}

/** A live step, as a thread row. A step still "running" in a sub-agent that is no longer running was
 *  cut off — it never returned, and saying it is still going would be the lie. */
export function liveThreadItem(r: ActivityRow, subagentRunning: boolean): ThreadItem {
  const status: ActionStatus = r.status === 'running' && !subagentRunning ? 'stopped' : r.status
  return {
    kind: 'tool', id: r.id, tool: r.tool, args_json: r.args, result: r.result, status,
    summary: r.summary, ms: r.ms ?? null, atMs: r.at, has_screenshot: r.hasShot ? 1 : 0, has_video: r.hasVideo ? 1 : 0,
  }
}

export function mergeThread(
  fetched: ThreadItem[] | undefined, live: ThreadItem[],
): ThreadItem[] | undefined {
  // undefined stays undefined when there is nothing live: the row does not yet know whether empty
  // is the truth, and "Nothing was recorded" printed on a guess is exactly what it must not say.
  if (!fetched || fetched.length === 0) return live.length > 0 ? live : fetched
  if (live.length === 0) return fetched
  const written = new Set(fetched.map((f) => f.id).filter(Boolean))
  const unwritten = live.filter((l) => !l.id || !written.has(l.id))
  return unwritten.length > 0 ? [...fetched, ...unwritten] : fetched
}

function resultOf(row: ThreadItem): Record<string, unknown> | undefined {
  if (row.result) return row.result
  if (!row.result_json) return undefined
  // Parsed per call, not cached by row: every caller memoises per row, and a module-level cache
  // keyed on rows that a store keeps kept a parsed copy of every result for the life of the page.
  try { return JSON.parse(row.result_json) } catch { return undefined }
}

/** A thread's tool row as the one action view every surface renders. */
export function toolActionFromThread(row: ThreadItem): ToolActionData {
  const result = resultOf(row)
  const r = result as { url?: string; new_url?: string } | undefined
  return {
    id: row.id, tool: row.tool || '', args: row.args_json || '', result,
    status: row.status ?? (row.ok === 0 ? 'error' : 'done'),
    summary: row.summary || '', ms: row.ms ?? undefined,
    at: row.atMs ?? dbTimeMs(row.at || undefined),
    url: r?.url || r?.new_url, hasShot: row.has_screenshot === 1, hasVideo: row.has_video === 1,
  }
}
