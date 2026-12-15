// Pure parsing for the /skill command, so App.tsx stays thin and this is unit-tested.
export type SkillCommand =
  | { kind: 'list' }
  | { kind: 'usage'; slug: string }
  | { kind: 'unknown'; slug: string }
  | { kind: 'run'; slug: string; task: string }

export function parseSkillCommand(text: string, slugs: string[]): SkillCommand {
  const rest = text.replace(/^\/skill\s*/, '')
  const m = rest.match(/^(\S+)\s*([\s\S]*)$/)
  if (!m) return { kind: 'list' }
  const slug = m[1]
  const task = m[2].trim()
  if (!slugs.includes(slug)) return { kind: 'unknown', slug }
  if (!task) return { kind: 'usage', slug }
  return { kind: 'run', slug, task }
}
