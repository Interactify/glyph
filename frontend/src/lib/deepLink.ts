// ?project=<pid>&session=<sid>: what a push notification opens, and what the address bar shows
// for the selected session so a reload (or a home-screen launch) lands back on it.
export function read(search: string): { projectId?: string; sessionId?: string } {
  const q = new URLSearchParams(search)
  const clean = (v: string | null) => (v && /^[\w.-]{1,128}$/.test(v) ? v : undefined)
  return { projectId: clean(q.get('project')), sessionId: clean(q.get('session')) }
}

export function write(projectId: string, sessionId: string): void {
  const u = new URL(window.location.href)
  if (u.searchParams.get('project') === projectId && u.searchParams.get('session') === sessionId) return
  u.searchParams.set('project', projectId)
  u.searchParams.set('session', sessionId)
  history.replaceState(history.state, '', u.pathname + u.search + u.hash)
}

// ?github=connected&owner=… | ?github=error&reason=… — where GitHub's app setup sends the browser
// back to (backend /api/github/app/created and /installed).
export type GithubReturn = { kind: 'connected' | 'error'; owner: string; reason: string }

export function githubReturn(search: string): GithubReturn | null {
  const q = new URLSearchParams(search)
  const kind = q.get('github')
  if (kind !== 'connected' && kind !== 'error') return null
  const clean = (v: string | null) => (v && /^[\w.-]{1,64}$/.test(v) ? v : '')
  return { kind, owner: clean(q.get('owner')), reason: clean(q.get('reason')) }
}

export function githubReturnMessage(r: GithubReturn): string {
  if (r.kind === 'connected') return `GitHub connected${r.owner ? ` for ${r.owner}` : ''}`
  if (r.reason === 'expired') return 'Connecting GitHub took too long or was started elsewhere — press Connect GitHub again'
  if (r.reason === 'unknown-installation') return 'GitHub installed an app Glyph does not know — connect again from Repos'
  return 'GitHub did not hand the new app to Glyph — press Connect GitHub again'
}

// Drop the ?github=… marker once read, keeping everything else in the address.
export function clearGithubReturn(): void {
  const u = new URL(window.location.href)
  for (const k of ['github', 'owner', 'reason']) u.searchParams.delete(k)
  history.replaceState(history.state, '', u.pathname + u.search + u.hash)
}
