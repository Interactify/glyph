import { describe, it, expect } from 'vitest'
import { splitLanded, isLanded } from './landedProposals'

const p = (status: string) => ({ status })

describe('splitLanded', () => {
  it('keeps finished work off the board by default', () => {
    const all = [p('merged'), p('proposed'), p('merged')]
    const r = splitLanded(all)
    expect(r.visible).toEqual([p('proposed')])
    expect(r.landedCount).toBe(2)
  })

  it('offers them back rather than discarding them', () => {
    const all = [p('merged'), p('proposed')]
    expect(splitLanded(all, true).visible).toEqual(all)
  })

  it('an accepted initiative counts as landed', () => {
    expect(isLanded(p('accepted'))).toBe(true)
  })

  it('a finding whose plan finished counts as landed; a delivered fix does not', () => {
    expect(isLanded({ status: 'delivered', source: { plan_done: true } })).toBe(true)
    expect(isLanded({ status: 'delivered', source: { fix_branch: 'improve/fix-1' } })).toBe(false)
    expect(isLanded({ status: 'planned', source: { plan_session_id: 's' } })).toBe(false)
  })

  it('an open PR is still outstanding work', () => {
    // it has been built and pushed, but somebody still has to merge it
    expect(isLanded(p('pr_open'))).toBe(false)
    expect(splitLanded([p('pr_open')]).visible).toHaveLength(1)
  })

  it('anything a human still has to act on stays visible', () => {
    for (const s of ['proposed', 'failed', 'needs_manual', 'in_progress', 'review', 'improving']) {
      expect(splitLanded([p(s)]).visible).toHaveLength(1)
    }
  })

  it('reports when the whole board has been worked through', () => {
    expect(splitLanded([p('merged'), p('merged')]).allLanded).toBe(true)
    expect(splitLanded([p('merged'), p('proposed')]).allLanded).toBe(false)
    expect(splitLanded([]).allLanded).toBe(false)      // an empty board is not an achievement
  })

  it('an item set aside ("not now") is off the board by default, counted, and offered back', () => {
    const all = [p('deferred'), p('proposed'), p('merged')]
    const r = splitLanded(all)
    expect(r.visible).toEqual([p('proposed')])
    expect(r.deferredCount).toBe(1)
    expect(r.landedCount).toBe(1)          // not landed: nothing was done with it
    expect(isLanded(p('deferred'))).toBe(false)
    expect(splitLanded(all, true).visible).toEqual(all)
  })

  it('a board of landed work with items set aside does not read as all landed', () => {
    expect(splitLanded([p('merged'), p('deferred')]).allLanded).toBe(false)
  })
})
