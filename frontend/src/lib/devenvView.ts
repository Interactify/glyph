// Small pure helpers so the panel stays thin and this stays testable.
// `port`/`url`/`lan_url` are per-service (not `start_environment`'s aggregated `preview`): nothing
// renders them yet, but the API sends them and the store must not silently drop them.
export type DevService = {
  name: string; where: string; start: string; source: string; state?: string; reason?: string
  port?: number; url?: string; lan_url?: string
}

// What the README route decided about the run that just happened: write a section (nothing
// documents this yet), propose a correction (the README says something different), or none.
export type DevReadme = { ok: boolean; action?: 'write' | 'propose' | 'none'; why?: string; error?: string }

// What `POST /devenv/start` decided about `projects.preview_url`: a URL is written only when the
// dev server printed one AND the field was empty, so `written: false` is the normal case, not a
// failure. `url` is what was observed even when it was not written.
//
// `lan_url` is a DIFFERENT address for a different consumer, never a better version of `url`. Glyph
// may be running on another computer, and everything that reads `preview_url` runs there — loopback
// is right for them. `lan_url` is the address the dev server printed on its own Network line, which
// is the only thing a browser on this machine can open. Empty means the server printed no such
// line, which is the evidence it bound to loopback only — not a parse failure.
export type DevPreview = { written: boolean; url?: string; reason?: string; lan_url?: string }

const README_HEADLINE: Record<string, string> = {
  write: 'Wrote a Development section to README.md',
  propose: 'README.md already documents this — proposed a correction',
  none: 'Left README.md alone',
}

// Never invent a headline for an action we don't know: an unrecognised action is reported as-is.
export function readmeHeadline(r: DevReadme): string {
  if (r.error) return r.error
  return README_HEADLINE[r.action ?? ''] ?? `README: ${r.action ?? 'unknown'}`
}

const WHERE: Record<string, string> = {
  host: 'on the host',
  compose: 'via compose',
  'in-container': 'in container',
}

// `source` ('detected' | 'declared') is part of the domain type and carried through the store,
// but no Task-6 route sends it yet — a `declared` branch here could never render, so it's left
// out rather than shipped dead. Bring it back once a status route actually carries `source`.
export function serviceLabel(s: DevService): string {
  return WHERE[s.where] ?? s.where
}

// The rich view is your own terminal: rendering a tmux pane in the browser would need xterm.js
// plus a PTY bridge, which is out of scope.
export function attachHint(projectId: string): string {
  return `tmux attach -t glyph-${projectId}`
}
