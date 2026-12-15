// Mirror of backend _slug (knowledge/store.py): lowercase, non-alphanumeric runs → '-',
// trim '-', fall back to 'skill'. Frontend and backend MUST agree so /skill args match.
export function slugify(name: string): string {
  const s = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
  return s || 'skill'
}
