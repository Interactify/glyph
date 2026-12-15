type Loc = { origin: string; protocol: string; host: string }
export function apiBase(envOverride?: string, loc: Loc = window.location): string {
  return envOverride ?? loc.origin
}
export function wsUrl(envOverride?: string, loc: Loc = window.location): string {
  if (envOverride) return envOverride
  const scheme = loc.protocol === 'https:' ? 'wss' : 'ws'
  return `${scheme}://${loc.host}/ws`
}
