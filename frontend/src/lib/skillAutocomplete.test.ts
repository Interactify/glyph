import { describe, it, expect } from 'vitest'
import { skillSuggestions } from './skillAutocomplete'

const slugs = ['building-a-website', 'brainstorming', 'visual-polish']

describe('skillSuggestions', () => {
  it('returns null when not a /skill prefix', () => {
    expect(skillSuggestions('hello', slugs)).toBeNull()
    expect(skillSuggestions('/model x', slugs)).toBeNull()
  })
  it('returns all slugs right after "/skill "', () => {
    expect(skillSuggestions('/skill ', slugs)).toEqual(slugs)
  })
  it('filters by the typed partial', () => {
    expect(skillSuggestions('/skill b', slugs)).toEqual(['building-a-website', 'brainstorming'])
  })
  it('returns null once a task word has started (space after slug)', () => {
    expect(skillSuggestions('/skill visual-polish ', slugs)).toBeNull()
  })
})
