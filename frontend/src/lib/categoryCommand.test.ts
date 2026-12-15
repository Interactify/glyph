import { describe, expect, it } from 'vitest'
import { categoryCommand } from './sessionModel'

describe('/category', () => {
  const names = ['Code', 'Writing']

  it('matches a name case-insensitively and sets the canonical one', () => {
    expect(categoryCommand('code', names, false)).toEqual({ set: 'Code', note: 'Model category set to "Code"' })
  })

  it('refuses an unknown name and sets nothing', () => {
    expect(categoryCommand('nope', names, false)).toEqual({ note: 'Unknown category "nope" — Categories: Code, Writing' })
  })

  it('clears with none or default', () => {
    expect(categoryCommand('none', names, false)).toEqual({ set: '', note: 'Category cleared' })
    expect(categoryCommand('Default', names, false)).toEqual({ set: '', note: 'Category cleared' })
  })

  it('says when the conversation has its own model', () => {
    const own = ' (this conversation has its own model; the category applies when it follows Settings)'
    expect(categoryCommand('writing', names, true).note).toBe('Model category set to "Writing"' + own)
    expect(categoryCommand('none', names, true).note).toBe('Category cleared' + own)
    expect(categoryCommand('nope', names, true).note).not.toContain('own model')
  })

  it('lists the categories without an argument', () => {
    expect(categoryCommand('', names, false)).toEqual({ note: 'Categories: Code, Writing — /category <name>' })
    expect(categoryCommand('', [], false)).toEqual({ note: 'No model categories yet — add them in Settings' })
  })
})
