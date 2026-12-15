// Local wall-clock HH:MM:SS for the timestamp shown next to messages and activity rows.
export function fmtClock(at?: number): string {
  if (at == null) return ''
  const d = new Date(at)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

// How long a SUB-AGENT ran, which is not the same question as how long a tool call took. fmtMs is
// right for a step and wrong here: sub-agents run for minutes and hours (24 of one run's 68 hours
// were spent inside them), and "1832.0s" is not an answer to "how long did that take".
export function fmtDuration(ms?: number): string {
  if (ms == null) return ''
  if (ms < 1000) return `${ms}ms`
  const s = Math.round(ms / 1000)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${s % 60}s`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}
