// Compact relative time ("2m", "3t", "5d") for timestamps. Backend stores UTC in the
// sqlite "YYYY-MM-DD HH:MM:SS" form, so normalise to ISO + Z before parsing.
export function parseDbTime(iso: string): number {
  const norm = iso.includes('T') ? iso : iso.replace(' ', 'T')
  const withZ = /[Z+]|[+-]\d\d:\d\d$/.test(norm) ? norm : norm + 'Z'
  return Date.parse(withZ)
}

export function relTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const t = parseDbTime(iso)
  if (Number.isNaN(t)) return ''
  const s = Math.max(0, Math.floor((Date.now() - t) / 1000))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h}t`
  return `${Math.floor(h / 24)}d`
}
