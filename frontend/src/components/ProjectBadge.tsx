import type { CSSProperties } from 'react'

/**
 * The theme's own colours a badge may take: each is already painted as text and held to 4.5:1 on
 * the surfaces in every theme (themes/themes.test.ts), which is how the badge uses it, over a light
 * tint of itself. `--danger` and `--warn` are left out: beside a ◆ or ✗ they would read as a status,
 * and a badge is only a name.
 */
const TONES = ['--accent', '--accent-2', '--purple', '--success', '--info'] as const

/** A small, stable hash (FNV-1a) of the project id, so a project keeps its colour across renames. */
function hash(s: string): number {
  let h = 0x811c9dc5
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 0x01000193)
  }
  return h >>> 0
}

/** Two letters: the first letters of the first two words, else the first two letters. */
export function badgeLetters(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean)
  const letters = words.length >= 2 ? words[0][0] + words[1][0] : (words[0] ?? '').slice(0, 2)
  return letters.toUpperCase()
}

/** A project's two-letter mark, coloured by its id from the theme's accent tokens. */
export function ProjectBadge({ projectId, name }: { projectId: string; name: string }) {
  const tone = TONES[hash(projectId) % TONES.length]
  const style: CSSProperties = {
    color: `var(${tone})`,
    background: `color-mix(in srgb, var(${tone}) 18%, transparent)`,
  }
  return (
    <span
      data-project-badge=""
      aria-hidden="true"
      style={style}
      className="shrink-0 inline-flex items-center justify-center w-[22px] h-[15px] text-[9px] font-semibold leading-none tracking-wide"
    >
      {badgeLetters(name)}
    </span>
  )
}
