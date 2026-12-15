/**
 * Edit / Regenerate / Branch resolve a conversation message to its database row BY POSITION among
 * user/assistant rows. That only works while the two lists contain the same rows.
 *
 * The sub-agent change broke it: the conversation no longer shows an assistant row that belongs to
 * a sub-agent, but /messages still returns it. Every edit then resolved to an earlier, unrelated
 * row — and truncating from the wrong row deletes real conversation history from the database.
 */
import { describe, it, expect } from 'vitest'
import { dbRowFor } from './resolveDbId'

const DB = [
  { id: 'u1', role: 'user', content: 'gør det', delegation_id: null },
  { id: 'sub1', role: 'assistant', content: 'sub-agent rapport', delegation_id: 'd1' },
  { id: 'sub2', role: 'assistant', content: 'endnu en rapport', delegation_id: 'd1' },
  { id: 'a1', role: 'assistant', content: 'orkestratorens svar', delegation_id: null },
  { id: 'u2', role: 'user', content: 'og så dette', delegation_id: null },
  { id: 'a2', role: 'assistant', content: 'sidste svar', delegation_id: null },
]

const CONV = [
  { id: 'c1', role: 'user', content: 'gør det' },
  { id: 'c2', role: 'assistant', content: 'orkestratorens svar' },
  { id: 'c3', role: 'user', content: 'og så dette' },
  { id: 'c4', role: 'assistant', content: 'sidste svar' },
]

describe('finding the database row a bubble came from', () => {
  it("does not count rows the conversation never showed", () => {
    expect(dbRowFor(DB as any, CONV as any, 'c3')).toBe('u2')
    expect(dbRowFor(DB as any, CONV as any, 'c2')).toBe('a1')
    expect(dbRowFor(DB as any, CONV as any, 'c4')).toBe('a2')
    expect(dbRowFor(DB as any, CONV as any, 'c1')).toBe('u1')
  })

  it('is undefined rather than wrong when the bubble is not a user/assistant row', () => {
    expect(dbRowFor(DB as any, CONV as any, 'nope')).toBeUndefined()
  })

  it('still works on a session that never delegated anything', () => {
    const plain = DB.filter((r) => !r.delegation_id)
    expect(dbRowFor(plain as any, CONV as any, 'c4')).toBe('a2')
  })

  it('an older server that does not send delegation_id behaves as it always did', () => {
    const noField = DB.filter((r) => !r.delegation_id).map(({ id, role, content }) => ({ id, role, content }))
    expect(dbRowFor(noField as any, CONV as any, 'c3')).toBe('u2')
  })
})
