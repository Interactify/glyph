import { describe, it, expect } from 'vitest'
import type { Message } from '../store/sessionState'
import { answerDigest, foldSecondOpinions, secondOpinionLine } from './secondOpinion'

const user = (id: string, content = 'Plan it.'): Message => ({ id, role: 'user', content })
const answer = (id: string, content = 'The plan.'): Message => ({ id, role: 'assistant', content })
const so = (id: string, extra: Partial<Message> = {}): Message => ({
  id, role: 'subagent', content: 'Second opinion (same model, fresh context)', refId: `second-opinion-${id}`,
  playbook: 'second-opinion', status: 'done', ...extra,
})
const note = (id: string, content: string, delegationId?: string): Message => ({
  id, role: 'note', content, ...(delegationId ? { delegationId } : {}),
})

// The text the backend writes to both the row and the note (second_opinion.message) and the note
// citations.citation_note() appends — the exact shapes, so a legacy row is read as it was written.
const LEGACY = 'Second opinion (same model, fresh context):\n\nThe order breaks src/m2.py:4.\n\n'
  + 'Checked 1 file reference in this review: 1 could not be confirmed — src/ghost.py:12 (no such file in this project).'

describe('which answer a review checked: a digest of its exact text', () => {
  it('is the backend digest, byte for byte (second_opinion.answer_digest, the same vector)', () => {
    expect(answerDigest('Change `src/m1.py:3` — then ✓'))
      .toBe('3d34b33e646f9d2ebfcf110cbd4747f357a21fb1652a1d41932e0960b466641d')
    expect(answerDigest('')).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855')
    // several blocks, and a character that is two bytes in UTF-8
    expect(answerDigest('x'.repeat(200) + 'é')).toBe('426b3e75ca0aabfd7d173560af5ed9558d7b221a927d0087ea97d9dd0e914d31')
  })
})

const A1 = 'Change src/m1.py:3, then src/m2.py:4.'
const A2 = 'Change src/m1.py:3, then end in src/m5.py:20.'
const anchored = (id: string, answer: string, extra: Partial<Message> = {}) =>
  so(id, { answerDigest: answerDigest(answer), ...extra })

describe('folding the second opinion onto the answer it checked — by identity, never position', () => {
  it('live order: the answer, then the review row and its stamped note → one report with its line', () => {
    const msgs = [user('u1'), answer('a1', A1), anchored('r1', A1, { summary: 'Second opinion (…):\n\nfine' }), note('n1', 'Second opinion (…):\n\nfine', 'second-opinion-r1')]
    const f = foldSecondOpinions(msgs)
    expect(f.rows.map((m) => m.id)).toEqual(['u1', 'a1'])
    expect(f.onReport.a1.map((m) => m.id)).toEqual(['r1'])
  })

  // The stored order of two runs where the person sent a follow-up during the first review and the
  // reviewer used tools (measured through a real _run, tests/backend/test_second_opinion.py): the
  // follow-up is written at once, each run's answer when it ends. Position put both reviews on a2.
  it('two runs, a follow-up sent during the review, a tool-using reviewer: each on its own answer', () => {
    const msgs = [user('u1'), user('u2'), answer('a1', A1), anchored('so1', A1, { summary: 'x' }), note('n1', 'x', 'second-opinion-so1'),
                  answer('a2', A2), anchored('so2', A2, { summary: 'y' }), note('n2', 'y', 'second-opinion-so2')]
    const f = foldSecondOpinions(msgs)
    expect(f.onReport).toEqual({ a1: [msgs[3]], a2: [msgs[6]] })
    expect(f.rows.map((m) => m.id)).toEqual(['u1', 'u2', 'a1', 'a2'])
  })

  it('the same with a reviewer that made no tool calls: its row is stored above the follow-up', () => {
    const msgs = [user('u1'), anchored('so1', A1, { summary: 'x' }), user('u2'), answer('a1', A1), note('n1', 'x', 'second-opinion-so1'),
                  anchored('so2', A2, { summary: 'y' }), answer('a2', A2), note('n2', 'y', 'second-opinion-so2')]
    const f = foldSecondOpinions(msgs)
    expect(Object.fromEntries(Object.entries(f.onReport).map(([k, v]) => [k, v.map((m) => m.id)])))
      .toEqual({ a1: ['so1'], a2: ['so2'] })
  })

  it('a walk started from the plan card says more with nobody speaking between: the line stays put', () => {
    const msgs = [user('u1'), answer('a1', A1), anchored('so1', A1), answer('p1', 'Phase 1 of 3 done.'),
                  answer('q1', '❓ Which database should the export use?')]
    expect(Object.keys(foldSecondOpinions(msgs).onReport)).toEqual(['a1'])
  })

  it('no answer with that text here, or no anchor at all: it stays where it ran, attached to nothing', () => {
    const lost = [user('u1'), answer('a1', 'something else'), anchored('r1', A1, { summary: 'x' }), note('n1', 'x', 'second-opinion-r1')]
    let f = foldSecondOpinions(lost)
    expect(f.rows.map((m) => m.id)).toEqual(['u1', 'a1', 'r1'])
    expect(f.onReport).toEqual({})
    const old = [user('u1'), so('r1'), answer('a1', A1)]                // recorded before the anchor
    f = foldSecondOpinions(old)
    expect(f.rows.map((m) => m.id)).toEqual(['u1', 'r1', 'a1'])
    expect(f.onReport).toEqual({})
  })

  it('a note it did not raise stays; a note from another sub-agent stays; other sub-agents stay', () => {
    const other: Message = { id: 'd', role: 'subagent', content: 'Research', refId: 'd1', playbook: 'research' }
    const msgs = [user('u1'), answer('a1', A1), other, note('n0', 'Context compressed'), note('n2', 'loop caught', 'd1'),
                  anchored('r1', A1, { summary: 'x' }), note('n1', 'x', 'second-opinion-r1')]
    expect(foldSecondOpinions(msgs).rows.map((m) => m.id)).toEqual(['u1', 'a1', 'd', 'n0', 'n2'])
  })

  // Only the review's own report note goes: the one equal to its row's result — or, for a review
  // that could not run, the backend's failed_notice of that reason (second_opinion.failed_notice).
  // A run-health notice raised inside the reviewer's own run (a loop caught, a retry) is stamped
  // with the same id and stays: the terminal client prints it, and the web must not hide it.
  it("a notice the reviewer's own run raised stays; only its report note is folded", () => {
    const msgs = [user('u1'), answer('a1', A1), anchored('r1', A1, { summary: 'The review.' }),
                  note('h1', 'Loop caught: the same read three times.', 'second-opinion-r1'),
                  note('n1', 'The review.', 'second-opinion-r1')]
    expect(foldSecondOpinions(msgs).rows.map((m) => m.id)).toEqual(['u1', 'a1', 'h1'])
  })

  it('a review that could not run: its failure note folds, a retry notice before it stays', () => {
    const why = 'it took longer than 600 seconds'
    const failed = [user('u1'), answer('a1', A1), anchored('r1', A1, { status: 'error', summary: why }),
                    note('h1', 'Retrying: the model returned nothing.', 'second-opinion-r1'),
                    note('n1', `The second opinion could not run: ${why}`, 'second-opinion-r1')]
    expect(foldSecondOpinions(failed).rows.map((m) => m.id)).toEqual(['u1', 'a1', 'h1'])
    // stopped mid-run (no failure note was said): nothing stamped is taken for its report
    const stopped = [user('u1'), answer('a1', A1), anchored('r1', A1, { status: 'error', summary: 'the run was stopped' }),
                     note('h1', 'Retrying: the model returned nothing.', 'second-opinion-r1')]
    expect(foldSecondOpinions(stopped).rows.map((m) => m.id)).toEqual(['u1', 'a1', 'h1'])
  })

  it("a session saved before the note was stamped: its note is the row's own text, word for word", () => {
    const msgs = [user('u1'), so('r1', { summary: LEGACY }), answer('a1'), note('n1', LEGACY),
                  note('n2', 'Second opinion (same model, fresh context):\n\nsomething else')]
    expect(foldSecondOpinions(msgs).rows.map((m) => m.id)).toEqual(['u1', 'r1', 'a1', 'n2'])
  })

  it('two reviews of one answer are both kept, in order', () => {
    const f = foldSecondOpinions([user('u1'), answer('a1', A1), anchored('r1', A1), anchored('r2', A1)])
    expect(f.onReport.a1.map((m) => m.id)).toEqual(['r1', 'r2'])
  })

  it('a conversation with no second opinion is handed back as it is', () => {
    const msgs = [user('u1'), answer('a1')]
    expect(foldSecondOpinions(msgs).rows).toBe(msgs)
  })
})

describe('what the line says, read off the record', () => {
  const review = (verdict: string, warning = '') => ({ verdict, label: 'same model, fresh context', review: 'The five claims…', warning })

  it('checking, while it runs', () => {
    expect(secondOpinionLine(so('r', { status: 'running' }))).toMatchObject({ tone: 'checking', text: 'Second opinion: checking…' })
  })

  it('holds only when the reviewer said so', () => {
    const l = secondOpinionLine(so('r', { review: review('holds') }))
    expect(l).toMatchObject({ tone: 'pass', label: 'same model, fresh context', body: 'The five claims…', warning: '' })
    expect(l.text).toBe('Second opinion: checked — the claims it tested hold')
  })

  it('problems is a warning, never a pass', () => {
    const l = secondOpinionLine(so('r', { review: review('problems', 'Checked 2 file references in this review: 1 could not be confirmed — x') }))
    expect(l.tone).toBe('warn')
    expect(l.text).toBe('Second opinion: found problems — read its notes')
    expect(l.warning).toMatch(/^Checked 2 file references/)
  })

  it('no verdict, a garbled one, or one the record downgraded: neutral — never "holds"', () => {
    for (const v of ['', 'holder', 'HOLDS?']) {
      const l = secondOpinionLine(so('r', { review: review(v) }))
      expect(l).toMatchObject({ tone: 'neutral', text: 'Second opinion: checked — read its notes' })
    }
    expect(secondOpinionLine(so('r', { review: review('unsure') })).text)
      .toBe('Second opinion: checked — it could not confirm every claim; read its notes')
  })

  it('failed or timed out: says so, with the reason the backend gave', () => {
    expect(secondOpinionLine(so('r', { status: 'error', summary: 'it took longer than 600 seconds' })))
      .toMatchObject({ tone: 'fail', text: 'Second opinion: could not run — it took longer than 600 seconds' })
    expect(secondOpinionLine(so('r', { status: 'error' })).text).toBe('Second opinion: could not run')
  })

  it('stopped: says so, with the reason the backend gave', () => {
    expect(secondOpinionLine(so('r', { status: 'stopped', summary: 'The run was stopped before the second opinion finished.' })))
      .toMatchObject({ tone: 'stopped', text: 'Second opinion: stopped — the run was stopped before the second opinion finished.' })
    // a name keeps its capitals
    expect(secondOpinionLine(so('r', { status: 'error', summary: 'RuntimeError (no details)' })).text)
      .toBe('Second opinion: could not run — RuntimeError (no details)')
    expect(secondOpinionLine(so('r', { status: 'error', summary: 'LM Studio went away' })).text)
      .toBe('Second opinion: could not run — LM Studio went away')
    expect(secondOpinionLine(so('r', { status: 'stopped' })).text).toBe('Second opinion: stopped before it finished')
  })

  it('a row recorded before outcomes existed: neutral, its review behind the click, its warning beside the line', () => {
    const l = secondOpinionLine(so('r', { summary: LEGACY }))
    expect(l.tone).toBe('neutral')
    expect(l.body).toBe('The order breaks src/m2.py:4.')
    expect(l.warning).toMatch(/^Checked 1 file reference in this review: 1 could not be confirmed/)
  })
})
