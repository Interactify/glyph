import { describe, expect, it } from 'vitest'
import { changeStarts, diffCounts, diffRows, foldUnchanged } from './diffRows'

const WHOLE = [
  'diff --git a/f b/f', 'index 1..2 100644', '--- a/f', '+++ b/f',
  '@@ -1,6 +1,6 @@', ' one', ' two', '-three', '+THREE', ' four', ' five', ' six', '',
].join('\n')

describe('a diff as an editor draws it', () => {
  it('numbers every line on both sides and marks what changed', () => {
    const rows = diffRows(WHOLE)
    expect(rows.map((r) => r.kind)).toEqual(['ctx', 'ctx', 'del', 'add', 'ctx', 'ctx', 'ctx'])
    expect(rows[2]).toEqual({ kind: 'del', old: 3, text: 'three' })
    expect(rows[3]).toEqual({ kind: 'add', new: 3, text: 'THREE' })
    expect(rows[6]).toEqual({ kind: 'ctx', old: 6, new: 6, text: 'six' })
    expect(diffCounts(rows)).toEqual({ added: 1, removed: 1 })
    expect(changeStarts(rows)).toEqual([2])
  })

  it('says what git left out between two hunks rather than joining them', () => {
    const rows = diffRows('@@ -1,1 +1,1 @@\n-a\n+b\n@@ -40,1 +40,1 @@\n-c\n+d\n')
    expect(rows[2]).toEqual({ kind: 'gap', text: '38 unchanged lines not shown' })
  })

  it('folds long unchanged stretches in "changes only", keeping three lines either side', () => {
    const lines = Array.from({ length: 30 }, (_, i) => (i === 15 ? '+NEW' : ` l${i}`))
    const rows = diffRows(`@@ -1,29 +1,30 @@\n${lines.join('\n')}\n`)
    const shown = foldUnchanged(rows)
    expect(shown).toEqual([
      { kind: 'fold', from: 0, to: 12 },
      { kind: 'rows', from: 12, to: 19 },
      { kind: 'fold', from: 19, to: 30 },
    ])
  })
})
