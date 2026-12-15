import { describe, it, expect } from 'vitest'
import { parseSlash, parseOnOff, parseThink, slashCompletions, SLASH_COMMANDS } from './slash'

const ctx = { skills: ['deploy', 'debug'], inherited: '', inheritedFrom: 'global default' }
const values = (text: string, c = ctx) => slashCompletions(text, c)?.map((x) => x.value) ?? null

describe('parseSlash — the one parser every / command goes through', () => {
  it('reads a known command and the rest of the line', () => {
    expect(parseSlash('/verify on')).toEqual({ name: 'verify', rest: 'on' })
    expect(parseSlash('/research why is the build slow?')).toEqual({ name: 'research', rest: 'why is the build slow?' })
    expect(parseSlash('/help')).toEqual({ name: 'help', rest: '' })
  })

  it('leaves anything that is not a known command alone — a pasted path is a message', () => {
    expect(parseSlash('/Users/alice/web')).toBeNull()
    expect(parseSlash('/opt/homebrew/bin')).toBeNull()
    expect(parseSlash('hello /verify on')).toBeNull()
    expect(parseSlash('/nope')).toBeNull()
  })

  it('knows every command the composer toggles moved into', () => {
    const names = SLASH_COMMANDS.map((c) => c.name)
    for (const n of ['think', 'approve-all', 'plan-mode', 'verify', 'research', 'skill', 'model', 'compress', 'help']) {
      expect(names).toContain(n)
    }
  })
})

describe('parseOnOff / parseThink', () => {
  it('takes on and off, and nothing else', () => {
    expect(parseOnOff('on')).toBe(true)
    expect(parseOnOff(' OFF ')).toBe(false)
    expect(parseOnOff('')).toBeNull()
    expect(parseOnOff('yes')).toBeNull()
  })

  it('takes the measured levels and inherit, and no alias', () => {
    expect(parseThink('high')).toBe('high')
    expect(parseThink('inherit')).toBe('')
    expect(parseThink('off')).toBe('off')
    for (const alias of ['xhigh', 'ultra', 'max', '']) expect(parseThink(alias)).toBeNull()
  })
})

describe('slashCompletions — the inline list under the composer', () => {
  it('is not computed for ordinary text', () => {
    expect(slashCompletions('hello', ctx)).toBeNull()
    expect(slashCompletions('', ctx)).toBeNull()
  })

  it('lists every command on a bare /', () => {
    expect(values('/')).toEqual(SLASH_COMMANDS.map((c) => (c.args ? `/${c.name} ` : `/${c.name}`)))
  })

  it('narrows by what is typed', () => {
    expect(values('/ve')).toEqual(['/verify '])
    expect(values('/p')).toEqual(['/plan-mode '])
  })

  it('offers on/off once a toggle command is complete', () => {
    expect(values('/approve-all ')).toEqual(['/approve-all on', '/approve-all off'])
    expect(values('/plan-mode o')).toEqual(['/plan-mode on', '/plan-mode off'])
    expect(values('/verify of')).toEqual(['/verify off'])
  })

  it('offers only the levels that measurably do something, with inherit first', () => {
    const items = slashCompletions('/think ', ctx)!
    expect(items.map((i) => i.value)).toEqual(
      ['/think inherit', '/think off', '/think low', '/think medium', '/think high'])
    for (const alias of ['minimal', 'xhigh', 'ultra', 'max']) {
      expect(items.some((i) => i.value.endsWith(alias))).toBe(false)
    }
  })

  it('says what inherit inherits, and from where — or that nothing is set', () => {
    const inherit = (c: typeof ctx) => slashCompletions('/think ', c)![0].hint
    expect(inherit({ ...ctx, inherited: 'medium', inheritedFrom: 'project' })).toMatch(/inherits medium from the project/i)
    expect(inherit({ ...ctx, inherited: 'low', inheritedFrom: 'global default' })).toMatch(/inherits low from the global default/i)
    expect(inherit(ctx)).toMatch(/no level set anywhere/i)
  })

  it('promises only the order until the model is measured', () => {
    const high = slashCompletions('/think h', ctx)!
    expect(high).toHaveLength(1)
    expect(high[0].hint).toBe('most thinking')
  })

  it('says what each level measured on the configured model', () => {
    // GLM-5.3-Flash, 2026-10-15: the names alone put `high` below `medium`.
    const measured = { off: 'no thinking', low: 'thinks ~120 chars', medium: 'same as high on this model',
                       high: 'thinks ~9k chars' }
    const hints = Object.fromEntries(slashCompletions('/think ', { ...ctx, effortHints: measured })!
      .map((i) => [i.value.replace('/think ', ''), i.hint]))
    expect(hints.high).toBe('thinks ~9k chars')
    expect(hints.medium).toBe('same as high on this model')
  })

  it('hides a completion that is exactly what is typed, so Enter sends it', () => {
    expect(values('/help')).toEqual([])
    expect(values('/verify on')).toEqual([])
    expect(values('/think high')).toEqual([])
  })

  it('keeps completing skill slugs the way it always did', () => {
    expect(values('/skill de')).toEqual(['/skill deploy ', '/skill debug '])
    expect(values('/skill dep')).toEqual(['/skill deploy '])
  })

  it('stops completing once the arguments are being written', () => {
    expect(slashCompletions('/research why', ctx)).toBeNull()
    expect(slashCompletions('/verify on now', ctx)).toBeNull()
    expect(slashCompletions('/skill deploy the app', ctx)).toBeNull()
  })
})
