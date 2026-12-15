import { describe, it, expect } from 'vitest'
import swSource from '../../public/sw.js?raw'
import { targetUrl } from './swLogic'

const O = 'https://mac.tail.ts.net'

describe('targetUrl', () => {
  it('keeps a same-origin url', () => {
    expect(targetUrl(`${O}/?project=p&session=s`, O)).toBe(`${O}/?project=p&session=s`)
  })
  it('replaces a foreign origin with the root', () => {
    expect(targetUrl('https://evil.example/?session=s', O)).toBe(`${O}/`)
  })
})

const squash = (s: string) => s.replace(/\s+|;/g, '')

describe('sw.js', () => {
  const src = squash(swSource)
  it('inlines the same function bodies as swLogic.ts', () => {
    for (const fn of [targetUrl]) {
      const body = squash(fn.toString().replace(/^[^{]*\(/, 'function' + fn.name + '('))
      expect(src).toContain(body)
    }
  })
  it('shows every push (no suppression in the worker)', () => {
    expect(src).not.toContain('shouldShow')
  })
  it('has no fetch handler and no cache', () => {
    expect(src).not.toMatch(/addEventListener\(["']fetch["']/)
    expect(src).not.toContain('caches.')
  })
})
