/**
 * A unified diff as the rows an editor draws: each line of the file with its old and new line
 * number, marked as unchanged, added or removed. The Changes tab asks for the WHOLE file around the
 * change (`whole=1`), so the rows are the file as it now reads with the change marked in it — the
 * way Cursor and VS Code show a change — rather than git's three lines either side of each hunk.
 *
 * A diff that is not whole (a server without the parameter, or a hunk cut by the size limit) still
 * parses: the stretch git left out between two hunks becomes one `gap` row saying so.
 */
export type DiffRow =
  | { kind: 'ctx' | 'add' | 'del'; old?: number; new?: number; text: string }
  | { kind: 'gap'; text: string }

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/

export function diffRows(diff: string): DiffRow[] {
  const rows: DiffRow[] = []
  let oldNo = 0
  let newNo = 0
  let inHunk = false
  for (const line of diff.replace(/\n$/, '').split('\n')) {
    const h = HUNK.exec(line)
    if (h) {
      const nextOld = Number(h[1])
      // What git skipped between this hunk and the last one — said, not silently joined.
      if (inHunk && nextOld > oldNo) rows.push({ kind: 'gap', text: `${nextOld - oldNo} unchanged lines not shown` })
      oldNo = nextOld
      newNo = Number(h[2])
      inHunk = true
      continue
    }
    if (!inHunk) continue                         // diff --git, index, ---, +++, mode lines
    if (line.startsWith('\\')) continue           // "\ No newline at end of file"
    const sign = line[0]
    const text = line.slice(1)
    if (sign === '+') rows.push({ kind: 'add', new: newNo++, text })
    else if (sign === '-') rows.push({ kind: 'del', old: oldNo++, text })
    else rows.push({ kind: 'ctx', old: oldNo++, new: newNo++, text })
  }
  return rows
}

/** How many lines were added and removed. */
export function diffCounts(rows: DiffRow[]): { added: number; removed: number } {
  let added = 0
  let removed = 0
  for (const r of rows) {
    if (r.kind === 'add') added++
    else if (r.kind === 'del') removed++
  }
  return { added, removed }
}

/** Where each change starts: the index of the first row of every run of added/removed rows. */
export function changeStarts(rows: DiffRow[]): number[] {
  const out: number[] = []
  rows.forEach((r, i) => {
    const changed = r.kind === 'add' || r.kind === 'del'
    const prev = rows[i - 1]
    if (changed && !(prev && (prev.kind === 'add' || prev.kind === 'del'))) out.push(i)
  })
  return out
}

/** "Changes only": the unchanged stretches longer than `context` lines either side of a change
 *  fold into one row each, which a click opens. Returns the runs of row indexes to show, with the
 *  folds between them. */
export type Shown = { kind: 'rows'; from: number; to: number } | { kind: 'fold'; from: number; to: number }

export function foldUnchanged(rows: DiffRow[], context = 3): Shown[] {
  const keep = rows.map((r) => r.kind !== 'ctx')
  const near = keep.slice()
  keep.forEach((k, i) => {
    if (!k) return
    for (let d = 1; d <= context; d++) {
      if (i - d >= 0) near[i - d] = true
      if (i + d < rows.length) near[i + d] = true
    }
  })
  const out: Shown[] = []
  let i = 0
  while (i < rows.length) {
    const shown = near[i]
    let j = i
    while (j < rows.length && near[j] === shown) j++
    // A fold of one line hides nothing worth a click.
    if (!shown && j - i === 1) out.push({ kind: 'rows', from: i, to: j })
    else out.push({ kind: shown ? 'rows' : 'fold', from: i, to: j })
    i = j
  }
  return out
}
