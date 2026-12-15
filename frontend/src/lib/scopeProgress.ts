// `guessed` = drafted by the model from the project description rather than stated by the
// user. Shown in the review so you know which lines are worth a second look.
export type ScopeDimension = { key: string; label: string; status: string; value: string; guessed?: boolean }
export type ScopeLedger = { active: boolean; confirmed: boolean }
export type ProjectSpecItem = {
  id: string; area: string; text: string; kind: string; status: string; covered_by_done?: string[]
}
export type ProjectSpecData = {
  active: boolean
  confirmed: boolean
  skipped_rest?: boolean
  mode?: string
  goal: string
  audience?: string
  tech_stack?: string
  quality_bar?: string
  reference?: string
  out_of_scope?: string[]
  open_topics?: string[]
  items: ProjectSpecItem[]
}

export function scopeProgress(dims: ScopeDimension[]): { covered: number; skipped: number; filled: number; total: number } {
  const covered = dims.filter((d) => d.status === 'covered').length
  const skipped = dims.filter((d) => d.status === 'skipped').length
  return { covered, skipped, filled: covered + skipped, total: dims.length }
}
