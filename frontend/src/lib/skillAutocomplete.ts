// Suggestions while typing the /skill slug. null = don't show a dropdown.
// Active only for "/skill <partial>" with no space yet after the partial.
export function skillSuggestions(text: string, slugs: string[]): string[] | null {
  const m = text.match(/^\/skill\s+(\S*)$/)
  if (!m) return null
  const partial = m[1]
  return slugs.filter((s) => s.startsWith(partial))
}
