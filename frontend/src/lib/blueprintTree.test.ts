import { describe, it, expect } from 'vitest'
import { flattenTree, afterLabel, type BlueprintNode } from './blueprintTree'

const n = (id: string, parent: string | null, children: string[] = []): BlueprintNode =>
  ({ id, title: id, status: 'todo', acceptance: '', interfaces: '', parent, children })

describe('flattenTree', () => {
  it('returns roots first, children indented, DFS order', () => {
    const rows = flattenTree([n('root', null, ['a', 'b']), n('a', 'root'), n('b', 'root', ['b1']), n('b1', 'b')])
    expect(rows.map((r) => [r.node.id, r.depth])).toEqual([
      ['root', 0], ['a', 1], ['b', 1], ['b1', 2],
    ])
  })
  it('is cycle-safe', () => {
    const rows = flattenTree([n('x', null, ['y']), n('y', 'x', ['x'])])
    expect(rows.length).toBe(2)   // no infinite loop
  })
  it('includes orphan nodes whose parent does not exist', () => {
    const rows = flattenTree([n('root', null), n('orphan', 'missing-parent')])
    const ids = rows.map((r) => r.node.id)
    expect(ids).toContain('root')
    expect(ids).toContain('orphan')
    expect(rows.find((r) => r.node.id === 'orphan')?.depth).toBe(0)
  })
})

describe('afterLabel', () => {
  const base = { id: 'x', title: 'X', status: 'todo', acceptance: '', interfaces: '', parent: null, children: [] }
  it('says nothing for an unstated after', () => {
    expect(afterLabel({ ...base })).toBe('')
    expect(afterLabel({ ...base, after: null })).toBe('')
  })
  it('says a task with after [] starts right away', () => {
    expect(afterLabel({ ...base, after: [] })).toBe('starts right away')
  })
  it('names what a task waits for', () => {
    expect(afterLabel({ ...base, after: ['03', '05'] })).toBe('after 03, 05')
  })
})
