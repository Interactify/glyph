/**
 * What one action did, laid out for the person who opens it.
 *
 * An action row used to open onto two unlabelled blocks: the arguments exactly as the model sent
 * them — a shell command as `{"command": "cd … && node -e \"…\\n…\""}` — and a result cascade that
 * ignored the flags the tools set, so a command Glyph refused to run read as if it had run, and a
 * timeout as `exit -9`. A sub-agent's steps could not be opened at all while it worked. This is the
 * one place that says, per tool, what was asked and what came back, so every surface that lists
 * actions shows the same thing.
 */
import { shellLabel, shortPath } from './describeStep'

export type ActionStatus = 'running' | 'done' | 'error' | 'stopped'

export type ActionInput = {
  tool: string
  args?: string | null
  result?: Record<string, unknown> | null
  status: ActionStatus
  summary?: string | null
}

export type Tone = 'plain' | 'danger' | 'warn'
export type Block = { label: string; text: string; tone?: Tone }
export type Note = { text: string; tone: 'info' | 'warn' | 'danger' }
export type ActionView = { notes: Note[]; blocks: Block[] }

/** A block longer than this is cut on screen; copying it still takes all of it. */
export const SHOWN_CHARS = 20000

/** A shown label for a folded row: WHAT the action was about, and how it ENDED. */
export type ActionLabel = { name: string; what: string; ending: string }

type Obj = Record<string, unknown>

export function parseArgs(text?: string | null): { args: Obj; parsed: boolean } {
  if (!text) return { args: {}, parsed: true }
  try {
    const v = JSON.parse(text)
    return v && typeof v === 'object' && !Array.isArray(v) ? { args: v as Obj, parsed: true } : { args: {}, parsed: false }
  } catch {
    return { args: {}, parsed: false }
  }
}

/** The browser tool's sub-action (navigate, click, …), or undefined. */
export function browserAction(args?: string | null): string | undefined {
  const a = parseArgs(args).args.action
  return typeof a === 'string' ? a : undefined
}

/** An MCP tool arrives as `<server>__<method>`; the server id is noise to a person. */
export function displayToolName(tool: string): string {
  return tool.includes('__') ? tool.split('__').pop()! : tool
}

const str = (v: unknown): string => (typeof v === 'string' ? v : '')
const has = (v: unknown): boolean => v !== undefined && v !== null && v !== ''
const pretty = (v: unknown): string => {
  if (typeof v === 'string') return v
  try { return JSON.stringify(v, null, 2) } catch { return String(v) }
}
/** `key: value` lines — how a person reads a handful of arguments. */
function keyLines(o: Obj, skip: string[] = []): string {
  return Object.entries(o)
    .filter(([k, v]) => !skip.includes(k) && has(v))
    .map(([k, v]) => `${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`)
    .join('\n')
}
function rest(o: Obj, skip: string[]): Obj {
  return Object.fromEntries(Object.entries(o).filter(([k, v]) => !skip.includes(k) && has(v)))
}
const firstLine = (s: string) => s.split('\n').map((l) => l.trim()).find(Boolean) || ''
const clip = (s: string, n = 90) => (s.length > n ? s.slice(0, n - 1).trimEnd() + '…' : s)

/** The part of an ssh command that runs on the other machine, or the command itself. */
function withoutSsh(command: string): string {
  const m = command.match(/^\s*ssh\s+(.+)$/s)
  if (!m) return command
  const tokens = m[1].trim().split(/\s+/)
  const VALUE_FLAGS = new Set(['-p', '-i', '-o', '-l', '-F', '-J', '-b', '-c', '-D', '-e', '-L', '-R', '-W'])
  let i = 0
  while (i < tokens.length && tokens[i].startsWith('-')) {
    i += VALUE_FLAGS.has(tokens[i]) ? 2 : 1
  }
  const remote = tokens.slice(i + 1).join(' ').trim().replace(/^(['"])(.*)\1$/s, '$2')
  return remote || command
}

export function actionLabel(tool: string, argsText?: string | null, summary?: string | null): ActionLabel {
  const { args } = parseArgs(argsText)
  const name = displayToolName(tool || 'step')
  const ending = (summary || '').trim()
  let what = ''
  if (tool === 'shell') {
    const cmd = str(args.command)
    what = cmd ? shellLabel(withoutSsh(cmd)) : ''
  } else if (tool === 'files' || tool === 'read' || tool === 'edit' || tool === 'write') {
    const action = str(args.action) || (tool === 'files' ? '' : tool)
    const path = str(args.path)
    what = [action, path ? shortPath(path) : ''].filter(Boolean).join(' ')
  } else if (tool === 'browser') {
    // The action itself is shown beside the name; this is its target.
    const url = str(args.url)
    const key = str(args.key)
    if (url) what = url.replace(/^https?:\/\//, '')
    else if (key) what = key
    else if (args.element_index != null) what = `#${args.element_index}${str(args.text) ? ` “${clip(str(args.text), 40)}”` : ''}`
    else if (args.x != null && args.y != null) what = `${Math.round(Number(args.x))},${Math.round(Number(args.y))}`
    else if (str(args.text)) what = `“${clip(str(args.text), 40)}”`
  } else if (tool === 'python') {
    what = firstLine(str(args.code).split('\n').filter((l) => !l.trim().startsWith('#')).join('\n'))
  } else if (tool === 'search' || tool === 'code_search') {
    what = str(args.query) || str(args.q) || str(args.pattern)
  } else if (tool === 'delegate') {
    what = firstLine(delegateTask(args))
  } else if (tool === 'mcp_call') {
    what = [str(args.server), str(args.tool)].filter(Boolean).join(' · ')
  }
  what = clip(what.replace(/\s+/g, ' ').trim())
  // An echo is only an echo of something the row shows: with no target, the summary is the text.
  const end = what ? endingFor(tool, args, ending) : ending
  return { name, what, ending: end === what ? '' : end }
}

/** The two parts of a folded row: the main text, and how it ended beside it. */
export function foldedLine(l: ActionLabel, args?: string | null): { main: string; ending: string } {
  return { main: l.what || l.ending || args || '', ending: l.what ? l.ending : '' }
}

const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/**
 * How an action ended, without repeating what the row already says it was about. Only an exact,
 * anchored echo of the arguments is removed — "🔎 <query> · 5 results" keeps "5 results" — and any
 * other summary (an error, a skip) is kept whole.
 */
function endingFor(tool: string, args: Obj, summary: string): string {
  let m: RegExpMatchArray | null = null
  if (tool === 'search' && str(args.query)) {
    m = summary.match(new RegExp(`^🔎 ${esc(str(args.query))} · (.+)$`, 's'))
    if (m) return m[1]
  } else if (tool === 'code_search' && str(args.pattern)) {
    m = summary.match(new RegExp(`^🔍 ${esc(str(args.pattern))} · (.+)$`, 's'))
    if (m) return m[1]
  } else if (tool === 'files' || tool === 'read' || tool === 'edit' || tool === 'write') {
    const path = str(args.path) || '.'
    // only the loop's own files summaries: `read <path> (N chars)`, `list <path> (N)`, `<action> <path>`
    m = summary.match(new RegExp(`^(read|list|write|append|edit) ${esc(path)}(?: \\((.+)\\))?$`, 's'))
    if (m) {
      const [, verb, paren] = m
      if (paren) return verb === 'list' ? `${paren} entries` : paren
      return verb === (str(args.action) || tool) ? '' : verb
    }
  }
  return summary
}

export function actionView(a: ActionInput): ActionView {
  const notes: Note[] = []
  const blocks: Block[] = []
  const tool = a.tool || ''
  const { args, parsed } = parseArgs(a.args)
  const r: Obj | undefined = a.result && typeof a.result === 'object' ? a.result : undefined

  if (a.args && !parsed) blocks.push({ label: 'Arguments, as the model sent them', text: a.args })

  if (tool === 'shell') shell(args, r, notes, blocks)
  else if (tool === 'python') python(args, r, notes, blocks)
  else if (tool === 'files' || tool === 'read' || tool === 'edit' || tool === 'write') files(tool, args, r, notes, blocks)
  else if (tool === 'browser') browser(args, r, notes, blocks)
  else if (tool === 'search' || tool === 'code_search') search(args, r, notes, blocks)
  else if (tool === 'delegate') delegate(args, r, notes, blocks)
  else if (tool === 'checklist' || tool === 'plan') checklist(args, r, notes, blocks)
  else generic(tool, args, r, blocks)

  if (r && str(r.error) && !blocks.some((b) => b.label === 'Error')) {
    blocks.push({ label: 'Error', text: str(r.error), tone: 'danger' })
  }
  if (r && str(r.warning)) notes.push({ text: str(r.warning), tone: 'warn' })
  if (r && str(r.hint)) notes.push({ text: str(r.hint), tone: 'info' })
  if (r && str(r.note)) notes.push({ text: str(r.note), tone: 'info' })

  if (!r) {
    if (a.status === 'running') notes.push({ text: 'Still running — the result shows here when it returns', tone: 'info' })
    else if (a.status === 'stopped') notes.push({ text: 'Stopped before it returned a result', tone: 'warn' })
    else if (a.status === 'error' && a.summary) blocks.push({ label: 'Error', text: a.summary, tone: 'danger' })
    else if (blocks.length === 0) notes.push({ text: 'No result was recorded for this action', tone: 'warn' })
  }
  return { notes, blocks }
}

function shell(args: Obj, r: Obj | undefined, notes: Note[], blocks: Block[]) {
  const cmd = str(args.command)
  if (cmd) blocks.push({ label: 'Command', text: cmd })
  const how = [
    str(args.workdir) && `in ${str(args.workdir)}`,
    args.timeout_sec != null && `time limit ${args.timeout_sec}s`,
    args.background === true && 'asked to run in the background',
  ].filter(Boolean) as string[]
  if (how.length) notes.push({ text: how.join(' · '), tone: 'info' })
  if (!r) return
  if (r.denied) notes.push({ text: 'Did not run — Glyph refused this command', tone: 'warn' })
  if (r.background) {
    notes.push({ text: 'Started in the background — its output is in the Processes tab', tone: 'info' })
    const proc = keyLines(rest(r, ['ok', 'background', 'hint']))
    if (proc) blocks.push({ label: 'Process', text: proc })
  }
  if (r.timed_out) notes.push({ text: 'Timed out — it was stopped before it finished', tone: 'danger' })
  if (r.exit_code != null && !r.denied) {
    notes.push({ text: `exit ${r.exit_code}`, tone: r.exit_code === 0 ? 'info' : 'danger' })
  }
  if (r.truncated) notes.push({ text: 'Long output was shortened by the shell tool — the start and the end are kept', tone: 'warn' })
  const out = str(r.stdout)
  const err = str(r.stderr)
  if (out) blocks.push({ label: 'Output', text: out })
  if (err) blocks.push({ label: r.denied ? 'Why' : 'Error output (stderr)', text: err, tone: r.denied ? 'warn' : 'plain' })
  if (!out && !err && !r.background && !r.error && !r.denied && r.exit_code != null) {
    blocks.push({ label: 'Output', text: '(no output)' })
  }
}

function python(args: Obj, r: Obj | undefined, notes: Note[], blocks: Block[]) {
  if (str(args.code)) blocks.push({ label: 'Code', text: str(args.code) })
  if (!r) return
  const code = r.exit_code ?? r.returncode
  if (code != null) notes.push({ text: `exit ${code}`, tone: code === 0 ? 'info' : 'danger' })
  if (r.timed_out) notes.push({ text: 'Timed out', tone: 'danger' })
  if (str(r.stdout)) blocks.push({ label: 'Output', text: str(r.stdout) })
  if (str(r.stderr)) blocks.push({ label: 'Error output (stderr)', text: str(r.stderr) })
}

function files(tool: string, args: Obj, r: Obj | undefined, notes: Note[], blocks: Block[]) {
  const action = str(args.action) || (tool === 'files' ? '' : tool)
  const path = str(args.path) || str(r?.path)
  const lines = args.start_line != null ? ` (lines ${args.start_line}–${args.end_line ?? 'end'})` : ''
  if (path) blocks.push({ label: action ? `${action} — file` : 'File', text: path + lines })
  if (action === 'write' || action === 'append') {
    blocks.push({ label: action === 'append' ? 'Content appended' : 'Content written', text: str(args.content) || '(empty)' })
  } else if (action === 'edit') {
    if (has(args.find)) blocks.push({ label: 'Replaced', text: str(args.find) })
    if (args.replace !== undefined) blocks.push({ label: 'With', text: str(args.replace) || '(nothing)' })
  }
  if (!r) return
  if (r.unchanged) notes.push({ text: 'The file already had exactly this content — nothing changed', tone: 'info' })
  if (str(r.changed)) blocks.push({ label: 'The changed lines, after the edit', text: str(r.changed) })
  if (typeof r.content === 'string') {
    if (r.total_lines != null) notes.push({ text: `lines ${r.start_line ?? 1}–${r.end_line ?? r.total_lines} of ${r.total_lines}`, tone: 'info' })
    if (r.truncated) notes.push({ text: 'The file is longer than what was read', tone: 'warn' })
    blocks.push({ label: 'Content', text: r.content || '(empty file)' })
  }
  if (Array.isArray(r.entries)) blocks.push({ label: 'Entries', text: (r.entries as unknown[]).join('\n') || '(empty folder)' })
}

function browser(args: Obj, r: Obj | undefined, notes: Note[], blocks: Block[]) {
  const request = keyLines(args)
  if (request) blocks.push({ label: 'Request', text: request })
  if (!r) return
  const address = str(r.new_url) || str(r.url)
  if (address) blocks.push({ label: 'Address', text: address })
  if (str(r.searched_for)) notes.push({ text: `searched the web for “${str(r.searched_for)}”`, tone: 'info' })
  // What `text` means depends on what the tool did: for a find it is the words looked for — already
  // in the request — never text the page has.
  const isFind = (str(r.action_done) || str(args.action)) === 'find'
  if (str(r.context)) blocks.push({ label: 'Found', text: str(r.context) })
  if (isFind) {
    const n = typeof r.count === 'number' ? r.count : undefined
    if (n === 0) notes.push({ text: `No match for “${str(r.text) || str(args.text)}” on this page`, tone: 'warn' })
    else if (n != null) {
      notes.push({ text: `${n} match${n === 1 ? '' : 'es'}${r.match_index != null ? ` — showing #${Number(r.match_index) + 1}` : ''}`, tone: 'info' })
    }
    if (Array.isArray(r.matches) && r.matches.length > 1) {
      blocks.push({ label: `Other matches (${r.matches.length})`, text: (r.matches as unknown[]).map(String).join('\n') })
    }
  } else if (str(r.text)) {
    blocks.push({ label: 'Page text', text: str(r.text) })
  }
  const shownKeys = ['ok', 'action_done', 'url', 'new_url', 'text', 'context', 'error', 'hint', 'note',
                     'searched_for', 'screenshot_b64', 'warning', ...(isFind ? ['count', 'match_index', 'matches', 'at'] : [])]
  const more = rest(r, shownKeys)
  if (Object.keys(more).length) blocks.push({ label: 'Result', text: pretty(more) })
}

function search(args: Obj, r: Obj | undefined, notes: Note[], blocks: Block[]) {
  const query = str(args.query) || str(args.q) || str(args.pattern)
  if (query) blocks.push({ label: 'Query', text: query })
  const other = keyLines(args, ['query', 'q', 'pattern'])
  if (other) blocks.push({ label: 'Options', text: other })
  if (!r) return
  if (Array.isArray(r.results)) {
    const text = (r.results as Obj[]).map((x) => {
      if (!x || typeof x !== 'object') return String(x)
      const title = str(x.title) || str(x.name)
      const where = str(x.url) || str(x.path) || str(x.source)
      const snip = str(x.snippet) || str(x.content) || str(x.text)
      return [title, where, snip].filter(Boolean).join('\n') || pretty(x)
    }).join('\n\n')
    blocks.push({ label: `Results (${(r.results as unknown[]).length})`, text: text || '(no results)' })
  } else if (Array.isArray(r.matches)) {
    const text = (r.matches as Obj[]).map((x) => {
      if (!x || typeof x !== 'object') return String(x)
      const at = [str(x.path) || str(x.file), x.line ?? x.line_number].filter(has).join(':')
      return [at, str(x.text) || str(x.content) || str(x.snippet)].filter(Boolean).join('  ') || pretty(x)
    }).join('\n')
    blocks.push({ label: `Matches (${(r.matches as unknown[]).length})`, text: text || '(no matches)' })
    if (r.truncated === true) {
      // The tool does not say how many matched in all, so no total is claimed.
      notes.push({ text: `The list was cut at the result limit — more lines matched than the ${(r.matches as unknown[]).length} shown`, tone: 'warn' })
    }
  } else {
    const more = rest(r, ['ok', 'error', 'hint', 'note', 'warning'])
    if (Object.keys(more).length) blocks.push({ label: 'Result', text: pretty(more) })
  }
}

// A delegate call is recorded as `tasks: [one]`; rows written before 9/10 carry `task`.
function delegateTask(args: Obj): string {
  return str(args.task) || (Array.isArray(args.tasks) ? args.tasks.map(str).filter(Boolean).join('\n') : '')
}

// A delegate returns at once and its sub-agent runs in the background (9/10): the row says where
// it is, never a bare done with no report.
function backgroundNote(r: Obj): string {
  if (r.status === 'already_running') return 'Already running — one report will come'
  if (r.status === 'queued') return 'Queued — starts when a slot frees'
  if (r.status === 'waiting') {
    const n = Number(r.waiting_for) || 0
    return `Waits for ${n} writer${n === 1 ? '' : 's'} to finish first`
  }
  return 'Started in the background — its report arrives as a message when it finishes'
}

function delegate(args: Obj, r: Obj | undefined, notes: Note[], blocks: Block[]) {
  if (delegateTask(args)) blocks.push({ label: 'Task', text: delegateTask(args) })
  if (str(args.playbook) || str(r?.playbook)) notes.push({ text: `playbook: ${str(args.playbook) || str(r?.playbook)}`, tone: 'info' })
  if (r && r.background) notes.push({ text: backgroundNote(r), tone: 'info' })
  if (r && str(r.result)) blocks.push({ label: 'Report', text: str(r.result) })
}

function stepText(st: unknown): string {
  if (typeof st === 'string') return st
  if (st && typeof st === 'object') {
    for (const k of ['step', 'text', 'description', 'title', 'name', 'value']) {
      const v = (st as Obj)[k]
      if (typeof v === 'string' && v) return v
    }
  }
  return String(st ?? '')
}

function checklist(args: Obj, r: Obj | undefined, notes: Note[], blocks: Block[]) {
  // What THIS call did, from its own arguments: those stay true whatever came after.
  if (Array.isArray(args.steps)) {
    blocks.push({ label: 'Set the checklist', text: (args.steps as unknown[]).map((st, i) => `${i + 1}. ${stepText(st)}`).join('\n') })
  }
  const steps = r && Array.isArray(r.steps) ? (r.steps as unknown[]) : undefined
  const summary = r ? str(r.summary) : ''
  if (typeof args.done === 'number') {
    const n = args.done
    // The list's size when THIS call ran: the count after the slash is fixed at call time.
    const sized = summary.match(/^\d+\/(\d+)/)
    const size = sized ? Number(sized[1]) : steps ? steps.length : undefined
    if (!r || size === undefined) {
      blocks.push({ label: 'Asked to tick off', text: `step ${n + 1}` })
    } else if (Number.isInteger(n) && n >= 0 && n < size) {
      blocks.push({ label: 'Ticked off', text: `step ${n + 1}${steps && steps[n] != null ? ` — ${stepText(steps[n])}` : ''}` })
    } else {
      notes.push({ tone: 'warn', text: size === 0
        ? `Asked to tick step ${n + 1}, but there was no checklist, so nothing was ticked`
        : `Asked to tick step ${n + 1}, but the checklist has ${size} step${size === 1 ? '' : 's'}, so nothing was ticked` })
    }
  }
  if (summary) notes.push({ text: `${summary} done after this call`, tone: 'info' })
  if (steps && steps.length) {
    // Results saved before the tool copied its list carry the ticks of LATER calls. The marks are
    // shown only when they agree with the count this call itself reported; otherwise only the steps.
    const k = Number((summary.match(/^(\d+)\//) || [])[1])
    const status = (st: unknown) => (st && typeof st === 'object' ? str((st as Obj).status) : '')
    const doneMarks = steps.filter((st) => status(st) === 'done').length
    const mark: Record<string, string> = { done: '[x]', active: '[>]', stopped: '[-]' }
    if (!summary || doneMarks === k) {
      blocks.push({ label: 'Checklist after this call', text: steps.map((st) => `${mark[status(st)] || '[ ]'} ${stepText(st)}`).join('\n') })
    } else {
      blocks.push({ label: 'Checklist', text: steps.map((st, i) => `${i + 1}. ${stepText(st)}`).join('\n') })
      notes.push({ text: 'The ticks saved with this step came from a later call, so they are not shown', tone: 'warn' })
    }
  }
  if (!Array.isArray(args.steps) && typeof args.done !== 'number' && !steps) {
    const request = keyLines(args)
    if (request) blocks.push({ label: 'Request', text: request })
  }
}

function generic(tool: string, args: Obj, r: Obj | undefined, blocks: Block[]) {
  // mcp_call passes on `args` — and only that — as the MCP tool's arguments; a pinned MCP tool is
  // `<server>__<method>` with its arguments at the top level.
  const isGateway = tool === 'mcp_call'
  const isObj = (v: unknown): v is Obj => !!v && typeof v === 'object' && !Array.isArray(v)
  const inner = isGateway && isObj(args.args) ? args.args : undefined
  if (isGateway) {
    const which = [str(args.server), str(args.tool)].filter(Boolean).join(' · ')
    if (which) blocks.push({ label: 'MCP tool', text: which })
  }
  const shownArgs = inner ?? (isGateway ? {} : args)
  if (Object.keys(shownArgs).length) {
    const flat = Object.values(shownArgs).every((v) => typeof v !== 'object' || v === null)
    blocks.push({ label: 'Arguments', text: flat ? keyLines(shownArgs) : pretty(shownArgs) })
  }
  if (isGateway) {
    // Keys the gateway ignores never reached the tool: shown as sent, never as its arguments.
    const ignored = rest(args, ['server', 'tool', 'args'])
    if (!inner && has(args.args)) ignored.args = args.args
    if (Object.keys(ignored).length) blocks.push({ label: 'Also sent (not passed to the tool)', text: pretty(ignored), tone: 'warn' })
  }
  if (!r) return
  for (const key of ['content', 'text', 'output', 'body', 'report', 'result']) {
    if (typeof r[key] === 'string' && str(r[key])) {
      blocks.push({ label: 'Result', text: str(r[key]) })
      const more = rest(r, ['ok', key, 'error', 'hint', 'note', 'warning'])
      if (Object.keys(more).length) blocks.push({ label: 'More', text: pretty(more) })
      return
    }
  }
  const more = rest(r, ['ok', 'error', 'hint', 'note', 'warning'])
  if (Object.keys(more).length) blocks.push({ label: 'Result', text: pretty(more) })
}
