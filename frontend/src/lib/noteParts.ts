/**
 * A note in the conversation, split into the eyebrow that says what KIND of note it is and the words.
 *
 * Notes are Glyph telling you what it did — a second opinion, a check of an answer's file references,
 * a run summary, a notice. They used to be one centred grey paragraph each, so "Second opinion
 * (qwen-27b):" and the review under it read as one run-on sentence. The label is read off the text
 * the server already writes; nothing is invented, and when there is no label the note is a "Note"
 * with every word of it left in the body.
 */
export type NoteParts = { label: string; body: string }

// "Second opinion (label):\n\n…" — a short first line ending in a colon, with more after it.
const LABELLED = /^([^\n]{1,60}):[ \t]*\n+([\s\S]*\S[\s\S]*)$/
// citations.citation_note(): "Checked N file reference(s) in this answer: …"
export const CITATIONS = /^Checked \d+ file references? in this /
// sessionState writes a run summary as "📋 <text>".
const SUMMARY = /^📋\s*/

export function noteParts(role: 'note' | 'learned', content: string): NoteParts {
  const text = content ?? ''
  if (role === 'learned') return { label: 'Learned', body: text }
  const labelled = LABELLED.exec(text)
  if (labelled) return { label: labelled[1].trim(), body: labelled[2].trim() }
  if (CITATIONS.test(text)) return { label: 'Citations', body: text }
  if (SUMMARY.test(text)) return { label: 'Summary', body: text.replace(SUMMARY, '') }
  return { label: 'Note', body: text }
}
