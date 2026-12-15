import { describe, it, expect } from 'vitest'
import { useSourceControl } from './sourceControl'
import type { SourceControlRepo } from '../lib/api'

// Final review M10a: the item polls every 15 s and App subscribes to the list, so an unchanged
// answer must not notify anyone.
describe('setRepos', () => {
  const repo = (): SourceControlRepo => ({
    part: '', root: '/repo', branch: 'master', detached: false, upstream: 'origin/master', ahead: 0,
    remote: 'origin', unpublished: 0, commits: [], files: [{ code: 'M', path: 'a' }], message: 'm',
  } as SourceControlRepo)

  it('keeps the same state for an answer equal to the last, and takes a changed one', () => {
    useSourceControl.getState().setRepos([repo()])
    const before = useSourceControl.getState().repos
    let notified = 0
    const off = useSourceControl.subscribe(() => { notified++ })
    useSourceControl.getState().setRepos([repo()])          // a new array, the same content
    expect(useSourceControl.getState().repos).toBe(before)
    expect(notified).toBe(0)
    useSourceControl.getState().setRepos([{ ...repo(), ahead: 1 }])
    expect(notified).toBe(1)
    off()
  })
})
