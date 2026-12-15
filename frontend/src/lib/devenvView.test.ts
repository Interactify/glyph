import { describe, it, expect } from 'vitest'
import { serviceLabel, attachHint, readmeHeadline, type DevService } from './devenvView'

const s = (o: Partial<DevService>): DevService =>
  ({ name: 'web', where: 'host', start: 'npm run dev', source: 'detected', ...o })

describe('devenvView', () => {
  it('says where a service runs, because that is the part detection cannot guess', () => {
    expect(serviceLabel(s({ where: 'in-container' }))).toContain('in container')
    expect(serviceLabel(s({ where: 'compose' }))).toContain('compose')
    expect(serviceLabel(s({ where: 'host' }))).toContain('host')
  })

  it('gives the attach command to copy, since the rich view lives in your terminal', () => {
    expect(attachHint('acme__app')).toBe('tmux attach -t glyph-acme__app')
  })
})

describe('readmeHeadline', () => {
  it('says which of the three things happened to the README', () => {
    expect(readmeHeadline({ ok: true, action: 'write' })).toMatch(/wrote/i)
    expect(readmeHeadline({ ok: true, action: 'propose' })).toMatch(/correction/i)
    expect(readmeHeadline({ ok: true, action: 'none' })).toMatch(/left/i)
  })

  it('surfaces an error rather than claiming something was written', () => {
    expect(readmeHeadline({ ok: false, error: 'not valid UTF-8' })).toBe('not valid UTF-8')
  })

  it('never invents a headline for an action it does not know', () => {
    expect(readmeHeadline({ ok: true, action: 'surprise' as never })).toContain('surprise')
  })
})
