import { describe, it, expect } from 'vitest'
import { noteParts } from './noteParts'

describe('noteParts — a note read as an eyebrow and a body', () => {
  it('takes a labelled first line as the eyebrow (the second opinion)', () => {
    const p = noteParts('note', 'Second opinion (qwen-27b):\n\nThe answer holds.\n\nChecked 3 file references.')
    expect(p.label).toBe('Second opinion (qwen-27b)')
    expect(p.body).toBe('The answer holds.\n\nChecked 3 file references.')
  })

  it('names a citation note for what it is', () => {
    const text = 'Checked 4 file references in this answer: 1 could not be confirmed — `a.py:9` (no such file).'
    const p = noteParts('note', text)
    expect(p.label).toBe('Citations')
    expect(p.body).toBe(text)
  })

  it('reads the summary marker as a label, not as part of the words', () => {
    expect(noteParts('note', '📋 Built the menu and its tests.')).toEqual({ label: 'Summary', body: 'Built the menu and its tests.' })
  })

  it('a plain notice is a Note, word for word', () => {
    expect(noteParts('note', '⚠ Konteksten er ved at være fuld')).toEqual({ label: 'Note', body: '⚠ Konteksten er ved at være fuld' })
  })

  it('a learned row is labelled Learned', () => {
    expect(noteParts('learned', 'Use the venv python')).toEqual({ label: 'Learned', body: 'Use the venv python' })
  })

  it('does not lift a long first sentence that happens to end in a colon', () => {
    const text = 'This is a rather long first line that explains a great many things before it ends:\nand more'
    expect(noteParts('note', text)).toEqual({ label: 'Note', body: text })
  })

  it('a label with nothing after it stays whole', () => {
    expect(noteParts('note', 'Queued:')).toEqual({ label: 'Note', body: 'Queued:' })
  })
})
