/**
 * The second opinion, shown on the report it checks.
 *
 * The engine reviews a plan-like answer after the run has answered (backend Engine._second_opinion):
 * a judge sub-agent with read-only tools, whose row carries the playbook "second-opinion", and one
 * note stamped with that row's id. Shown where they were recorded, that read as a "final" report and
 * then a second voice judging it underneath — a sub-agent row and a note after the answer. They are
 * folded onto the report instead: one line under it ("Second opinion: checking…", then the verdict),
 * the review behind a click, the thread behind another.
 *
 * Everything is matched on the record's structure, never on its position: the row by its playbook,
 * the note by the row id it is stamped with, the report by the digest of its exact text.
 */
import type { Message } from '../store/sessionState'
import { CITATIONS, noteParts } from './noteParts'

/** The playbook the backend opens the second opinion's row under (engine._open_judge_row). */
export const SECOND_OPINION_PLAYBOOK = 'second-opinion'

export const isSecondOpinion = (m: Message) => m.role === 'subagent' && m.playbook === SECOND_OPINION_PLAYBOOK

export type Folded = {
  /** The conversation's rows with the second opinions folded away. */
  rows: Message[]
  /** Report (assistant message) id → the second opinions that checked it, in order. */
  onReport: Record<string, Message[]>
}

// SHA-256, synchronous: the fold runs inside render, and crypto.subtle is async. Small, and pinned
// to the backend's hashlib on one vector by the tests (second_opinion.answer_digest).
const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
])

function sha256Hex(bytes: Uint8Array): string {
  const bitLen = bytes.length * 8
  const padded = new Uint8Array(((bytes.length + 9 + 63) >> 6) << 6)
  padded.set(bytes)
  padded[bytes.length] = 0x80
  const view = new DataView(padded.buffer)
  view.setUint32(padded.length - 8, Math.floor(bitLen / 0x100000000))
  view.setUint32(padded.length - 4, bitLen >>> 0)
  const h = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                             0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19])
  const w = new Uint32Array(64)
  const rotr = (x: number, n: number) => (x >>> n) | (x << (32 - n))
  for (let off = 0; off < padded.length; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(off + i * 4)
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3)
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10)
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0
    }
    let [a, b, c, d, e, f, g, hh] = h
    for (let i = 0; i < 64; i++) {
      const t1 = (hh + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0
      const t2 = ((rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0
      hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh
  }
  return Array.from(h, (x) => x.toString(16).padStart(8, '0')).join('')
}

const digests = new WeakMap<Message, string>()

/** Which answer a review checked, as the backend names it (second_opinion.answer_digest): SHA-256
 *  of the answer's exact text, UTF-8, in hex. */
export function answerDigest(text: string): string {
  return sha256Hex(new TextEncoder().encode(text ?? ''))
}

function digestOf(m: Message): string {
  let d = digests.get(m)
  if (d === undefined) {
    d = answerDigest(m.content)
    digests.set(m, d)
  }
  return d
}

/** The conversation with each second opinion moved onto the answer it checked — found by IDENTITY:
 *  the digest of the exact text it was handed, which its row carries from the moment it opens. Never
 *  by position: a run's messages are written when it ends and the person's next message the moment
 *  it is sent, and a walk started from the plan card goes on to say more with nobody speaking in
 *  between — all of which put a different answer "around" the review. A review whose answer is not
 *  here (or a row recorded before the anchor existed) stays where it ran, as the same line with its
 *  full verdict, and is attached to nothing. Its report note — which says the same as its line — is
 *  taken out either way; any other note it raised stays. Nothing else moves. */
/** The note the backend says when a review could not run, from the reason on its row
 *  (second_opinion.failed_notice — the backend test pins the same text). */
export const failedNotice = (why: string) => `The second opinion could not run: ${why}`

export function foldSecondOpinions(messages: Message[]): Folded {
  if (!messages.some(isSecondOpinion)) return { rows: messages, onReport: {} }
  // Review id → the texts of ITS report note: its row's result, word for word (the backend writes
  // the one text to both), or — when it could not run — failed_notice of that reason. Only those
  // fold: any other note stamped with the review (a loop caught or a retry inside its own run) is a
  // run-health signal and stays, as the terminal client prints it.
  const reports = new Map<string, Set<string>>()
  // A session saved before the note was stamped: its note is the row's own result, word for word
  // (the backend writes the one text to both). Equal to the record, not like it.
  const said = new Set<string>()
  const onReport: Record<string, Message[]> = {}
  const folded = new Set<number>()
  let answers: Map<string, string> | null = null      // digest → the LAST answer with that text
  messages.forEach((m, i) => {
    if (!isSecondOpinion(m)) return
    const result = (m.summary || '').trim()
    if (m.refId && result) {
      reports.set(m.refId, new Set([result, ...(m.status === 'error' ? [failedNotice(result)] : [])]))
    }
    if (result) said.add(result)
    if (!m.answerDigest) return
    if (!answers) {
      answers = new Map()
      for (const a of messages) if (a.role === 'assistant') answers.set(digestOf(a), a.id)
    }
    const id = answers.get(m.answerDigest)
    if (id === undefined) return
    folded.add(i)
    onReport[id] = [...(onReport[id] ?? []), m]
  })
  const rows = messages.filter((m, i) => {
    if (folded.has(i)) return false
    if (m.role !== 'note') return true
    if (m.delegationId) return !reports.get(m.delegationId)?.has(m.content.trim())
    return !said.has(m.content.trim())
  })
  return { rows, onReport }
}

export type LineTone = 'checking' | 'pass' | 'warn' | 'neutral' | 'fail' | 'stopped'

export type Line = {
  tone: LineTone
  /** The line itself: what the record says happened. */
  text: string
  /** The review, in plain words, for the expander ('' when there is none). */
  body: string
  /** What the code check found wrong with the review's OWN citations — shown beside the line,
   *  never only inside the folded text. '' when nothing. */
  warning: string
  /** Who gave it ("same model, fresh context", "model X"), when the record says. */
  label: string
}

/** A reason quoted after a dash, read as part of the sentence: a plain capitalised first word
 *  ("The run was stopped…") is lower-cased; a name ("RuntimeError", "LM Studio") is left alone. */
function inSentence(reason: string): string {
  return /^[A-Z][a-z]+\b/.test(reason) && !/^[A-Z][a-z]+[A-Z]/.test(reason)
    ? reason[0].toLowerCase() + reason.slice(1) : reason
}

/** One line for one second opinion, read off its row: status, the recorded verdict, the reason. */
export function secondOpinionLine(m: Message): Line {
  const raw = (m.summary || '').trim()
  const reason = inSentence(raw)
  if (m.status === 'running' || m.status === 'landing') {
    return { tone: 'checking', text: 'Second opinion: checking…', body: '', warning: '', label: '' }
  }
  if (m.status === 'error') {
    return { tone: 'fail', text: `Second opinion: could not run${reason ? ` — ${reason}` : ''}`,
             body: '', warning: '', label: '' }
  }
  if (m.status === 'stopped') {
    return { tone: 'stopped', text: `Second opinion: stopped${reason ? ` — ${reason}` : ' before it finished'}`,
             body: '', warning: '', label: '' }
  }
  const r = m.review
  let body = r ? r.review : ''
  let warning = r ? r.warning : ''
  if (!r && raw) {
    // Recorded before the outcome was: the row's own text — "Second opinion (label):", the review,
    // and, as its last paragraph, the citation check's note when there was one.
    body = noteParts('note', raw).body
    const paras = body.split(/\n{2,}/)
    if (paras.length > 1 && CITATIONS.test(paras[paras.length - 1])) {
      warning = paras.pop() as string
      body = paras.join('\n\n')
    }
  }
  const verdict = r?.verdict ?? ''
  const [tone, text]: [LineTone, string] =
    verdict === 'holds' ? ['pass', 'Second opinion: checked — the claims it tested hold']
    : verdict === 'problems' ? ['warn', 'Second opinion: found problems — read its notes']
    : verdict === 'unsure' ? ['neutral', 'Second opinion: checked — it could not confirm every claim; read its notes']
    : ['neutral', 'Second opinion: checked — read its notes']
  return { tone, text, body, warning, label: r?.label ?? '' }
}
