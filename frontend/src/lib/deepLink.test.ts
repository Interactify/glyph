import { describe, it, expect } from 'vitest'
import { read, write } from './deepLink'

describe('deepLink', () => {
  it('reads both ids', () => {
    expect(read('?project=p1&session=s1')).toEqual({ projectId: 'p1', sessionId: 's1' })
  })
  it('ignores junk', () => {
    expect(read('?project=<script>&session=')).toEqual({ projectId: undefined, sessionId: undefined })
    expect(read('')).toEqual({ projectId: undefined, sessionId: undefined })
  })
  it('write keeps other query keys and the hash', () => {
    window.history.replaceState(null, '', '/?x=1#h')
    write('p1', 's1')
    const u = new URL(window.location.href)
    expect(u.searchParams.get('x')).toBe('1')
    expect(u.searchParams.get('project')).toBe('p1')
    expect(u.searchParams.get('session')).toBe('s1')
    expect(u.hash).toBe('#h')
  })
})
