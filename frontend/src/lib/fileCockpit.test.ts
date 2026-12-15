import { describe, it, expect } from 'vitest'
import { formatElapsed, groupByFolder, taskProgress, capPreview, isCommentLine, fmtBytes } from './fileCockpit'
import type { FileWrite } from '../store/sessionState'
import type { BlueprintNode } from './blueprintTree'

const fw = (path: string, status: FileWrite['status'] = 'done'): FileWrite => ({
  path, folder: path.split('/').slice(0, -1).join('/'), name: path.split('/').pop()!,
  content: '', bytes: 0, status, at: 0,
})

describe('formatElapsed', () => {
  it('formats seconds as m:ss', () => {
    expect(formatElapsed(0)).toBe('0:00')
    expect(formatElapsed(5_000)).toBe('0:05')
    expect(formatElapsed(65_000)).toBe('1:05')
    expect(formatElapsed(600_000)).toBe('10:00')
  })
  it('clamps negative / non-finite to 0:00', () => {
    expect(formatElapsed(-1)).toBe('0:00')
    expect(formatElapsed(NaN)).toBe('0:00')
  })
})

describe('groupByFolder', () => {
  it('groups by folder in first-seen order, preserving file order', () => {
    const groups = groupByFolder([fw('a/one.js'), fw('b/two.js'), fw('a/three.js')])
    expect(groups.map((g) => g.folder)).toEqual(['a', 'b'])
    expect(groups[0].files.map((f) => f.name)).toEqual(['one.js', 'three.js'])
  })
  it('handles a root-level file (empty folder)', () => {
    const groups = groupByFolder([fw('top.js')])
    expect(groups[0].folder).toBe('')
  })
})

describe('taskProgress', () => {
  const nodes: BlueprintNode[] = [
    { id: 'n1', title: 'A', status: 'done', acceptance: '', interfaces: '', parent: null, children: ['n2'] },
    { id: 'n2', title: 'B', status: 'in_progress', acceptance: '', interfaces: '', parent: 'n1', children: [] },
    { id: 'n3', title: 'C', status: 'todo', acceptance: '', interfaces: '', parent: null, children: [] },
  ]
  it('returns null when there are no nodes', () => {
    expect(taskProgress([], 'n2')).toBeNull()
  })
  it('gives the 1-based index of the current task and the number of tasks — containers are not tasks', () => {
    expect(taskProgress(nodes, 'n2')).toEqual({ n: 1, m: 2 })  // n1 holds n2; the tasks are n2, n3
  })
  it('does not count a cancelled task in m — it is no work left', () => {
    const withCancelled = [...nodes, { ...nodes[2], id: 'n4', title: 'D', status: 'cancelled' }]
    expect(taskProgress(withCancelled, 'n3')).toEqual({ n: 2, m: 2 })
  })
  it('falls back to done-count+1 when the current task is unknown', () => {
    expect(taskProgress(nodes, null)).toEqual({ n: 1, m: 2 })  // no task done yet → n=1
  })
})

describe('capPreview', () => {
  it('returns content unchanged when under the cap', () => {
    expect(capPreview('a\nb\nc', 2000)).toBe('a\nb\nc')
  })
  it('caps long content and appends a truncation note', () => {
    const content = Array.from({ length: 2100 }, (_, i) => `line ${i}`).join('\n')
    const out = capPreview(content, 2000)
    expect(out.split('\n')).toHaveLength(2001)  // 2000 lines + the note line
    expect(out).toContain('100 more lines')
  })
})

describe('isCommentLine', () => {
  it('detects //, #, /* and * comment lines', () => {
    expect(isCommentLine('  // hi')).toBe(true)
    expect(isCommentLine('# hi')).toBe(true)
    expect(isCommentLine('/* block')).toBe(true)
    expect(isCommentLine(' * jsdoc')).toBe(true)
  })
  it('returns false for code lines', () => {
    expect(isCommentLine('const x = 1')).toBe(false)
  })
})

describe('fmtBytes', () => {
  it('formats B / KB / MB', () => {
    expect(fmtBytes(512)).toBe('512 B')
    expect(fmtBytes(1536)).toBe('1.5 KB')
    expect(fmtBytes(1024 * 1024 * 2)).toBe('2.0 MB')
  })
})
