import { describe, it, expect } from 'vitest'
import { slugify } from './slug'

describe('slugify (mirrors backend _slug)', () => {
  it('lowercases and hyphenates spaces', () => {
    expect(slugify('Building a website')).toBe('building-a-website')
  })
  it('collapses punctuation runs to a single hyphen', () => {
    expect(slugify('UI/UX design')).toBe('ui-ux-design')
  })
  it('trims leading/trailing hyphens', () => {
    expect(slugify('  Hej!  ')).toBe('hej')
  })
  it('falls back to "skill" when empty', () => {
    expect(slugify('!!!')).toBe('skill')
  })
})
