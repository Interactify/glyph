/**
 * A step, described by what it DOES.
 *
 * A tool summary is how a step ENDED, and for most steps that says nothing: 4,312 of 4,560 shell
 * calls on a real database are "exit 0". Showing it made the line under a collapsed sub-agent change
 * on every step and read the same every time, so it looked frozen. The arguments say what the step
 * is doing — the command, the file, the page — and that is what a person watching wants.
 */

/** Endings that describe nothing. A failure is still visible, as the row's colour. */
const EMPTY = new Set(['exit 0', 'ok', 'error', '📷 ok', 'done', 'success', 'true', ''])

const MAX = 70

export type StepLike = { tool?: string; args?: string; summary?: string }

export function describeStep(step: StepLike): string {
  const tool = step.tool || 'step'
  const args = parse(step.args)
  const summary = (step.summary || '').trim()

  if (tool === 'shell') {
    const cmd = typeof args.command === 'string' ? shellLabel(args.command) : ''
    return cmd || 'shell'
  }
  if (tool === 'files') {
    const action = str(args.action)
    const path = str(args.path)
    if (action && path) return clip(`${action} · ${shortPath(path)}`)
    if (!EMPTY.has(summary.toLowerCase())) return clip(summary)
    return action || 'files'
  }
  if (tool === 'browser') {
    const action = str(args.action) || 'browser'
    const url = str(args.url)
    if (url) return clip(`${action} · ${url.replace(/^https?:\/\//, '')}`)
    // Input the way a person gives it — say which key, where, how far.
    const at = (x: unknown, y: unknown) => `${Math.round(Number(x))},${Math.round(Number(y))}`
    const key = str(args.key) || str(args.text)
    if (action === 'press' && key) return clip(`press · ${key}`)
    if (action === 'drag' && args.to_x != null && args.x != null) return clip(`drag · ${at(args.x, args.y)} → ${at(args.to_x, args.to_y)}`)
    if (action === 'drag' && args.to_x != null && args.element_index != null) return clip(`drag · #${args.element_index} → ${at(args.to_x, args.to_y)}`)
    if (action === 'wheel' && args.delta_y != null) return clip(`wheel · ${args.delta_y}`)
    if (action === 'resize' && args.width != null) return clip(`resize · ${args.width}×${args.height}`)
    if (action === 'wait' && args.ms != null) return clip(`wait · ${args.ms} ms`)
    if (action === 'click' && args.element_index == null && args.x != null) return clip(`click · ${at(args.x, args.y)}`)
    // A summary that is only the action again ("console", "📷 press") says nothing twice.
    const said = summary.replace(/^📷\s*/, '').trim()
    if (said && said.toLowerCase() !== action && !EMPTY.has(said.toLowerCase())) return clip(`${action} · ${said}`)
    return action
  }
  if (tool === 'python') {
    const code = str(args.code)
    const line = code.split('\n').map((l) => l.trim()).find((l) => l && !l.startsWith('#'))
    return clip(line || 'python')
  }
  // MCP tools arrive as `<server>__<method>`; the server id is noise to a person.
  const name = tool.includes('__') ? tool.split('__').pop()!.replace(/_/g, ' ') : tool
  if (summary && !EMPTY.has(summary.toLowerCase())) return clip(`${name} · ${summary}`)
  return name
}

export function shellLabel(command: string): string {
  let c = command.trim()
  // The agent's own heading — `echo "=== what I am checking ==="` — is the best label there is.
  const heading = c.match(/echo\s+["']?=+\s*(.+?)\s*=+["']?/)
  if (heading) return clip(heading[1])
  // Every command in a project starts by going there.
  while (/^cd\s+\S+\s*&&\s*/.test(c)) c = c.replace(/^cd\s+\S+\s*&&\s*/, '')
  // Stop at the first thing that is not the step itself: output plumbing (pipes, redirects), a
  // heredoc, or the next command in a chain — a chain shows the first thing it does.
  c = c.split(/\s*(?:\d?>|\||;|&&|<<)/)[0].trim()
  return clip(c.replace(/\s+/g, ' '))
}

export function shortPath(p: string): string {
  // A session or delegation id is a folder name nobody reads — it pushed the file off the end.
  const parts = p.split('/').filter(Boolean).filter((seg) => !/^[0-9a-f]{16,}$/i.test(seg))
  return parts.length > 2 ? parts.slice(-2).join('/') : parts.join('/')
}

function clip(s: string): string {
  return s.length > MAX ? s.slice(0, MAX - 1).trimEnd() + '…' : s
}

function str(v: unknown): string {
  return typeof v === 'string' ? v : ''
}

function parse(text?: string): Record<string, unknown> {
  if (!text) return {}
  try {
    const v = JSON.parse(text)
    return v && typeof v === 'object' ? (v as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}
