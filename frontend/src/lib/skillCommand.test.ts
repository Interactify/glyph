import { describe, it, expect } from 'vitest'
import { parseSkillCommand } from './skillCommand'

const slugs = ['building-a-website', 'visual-polish']

describe('parseSkillCommand', () => {
  it('lists when no slug given', () => {
    expect(parseSkillCommand('/skill', slugs)).toEqual({ kind: 'list' })
    expect(parseSkillCommand('/skill   ', slugs)).toEqual({ kind: 'list' })
  })
  it('usage when slug but no task', () => {
    expect(parseSkillCommand('/skill visual-polish', slugs))
      .toEqual({ kind: 'usage', slug: 'visual-polish' })
  })
  it('unknown when slug not in list', () => {
    expect(parseSkillCommand('/skill nope build x', slugs))
      .toEqual({ kind: 'unknown', slug: 'nope' })
  })
  it('run when slug + task', () => {
    expect(parseSkillCommand('/skill building-a-website lav en portfolio', slugs))
      .toEqual({ kind: 'run', slug: 'building-a-website', task: 'lav en portfolio' })
  })
})
