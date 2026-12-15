// The palette's matcher: the letters typed have to appear in the label in order (a subsequence), and
// WHERE they land decides the score. No library — the whole thing is one small table walk.
//
//   +1  for every letter matched
//   +8  when it lands on the start of a word (after a space or punctuation, or a camelCase hump):
//       the initials are what a person types for a label ("pm" → Plan mode)
//   +5  when it follows the previous letter directly: typed together, found together
//   +4  when the label starts with it
//
// The best placement is found, not the first one: a left-to-right scan puts "dm" on the "m" of
// "demo" and never sees the word start of "mode". Labels are a few dozen characters and a query a
// few letters, so the table is tiny, and each row keeps a running maximum so it stays linear in the
// label per letter.

const LETTER = 1
const WORD_START = 8
const CONSECUTIVE = 5
const PREFIX = 4

function isWordStart(hay: string, j: number): boolean {
  if (j === 0) return true
  const prev = hay[j - 1]
  const cur = hay[j]
  if (!/[\p{L}\p{N}]/u.test(prev)) return true
  // camelCase: a capital right after a lower-case letter
  return cur !== cur.toLowerCase() && prev === prev.toLowerCase() && prev !== prev.toUpperCase()
}

/** How well `needle` matches `hay` (higher is better), or null when it does not match at all.
 *  Case is ignored; a blank needle matches everything at 0. */
export function fuzzyScore(needle: string, hay: string): number | null {
  const n = needle.toLowerCase()
  if (!n) return 0
  const h = hay.toLowerCase()
  if (n.length > h.length) return null
  const NONE = -Infinity
  // prev[j]: the best score with the previous letter of the needle placed exactly at hay[j].
  let prev: number[] = []
  for (let i = 0; i < n.length; i++) {
    const row = new Array<number>(h.length).fill(NONE)
    let bestBefore = NONE // max of prev[0 .. j-2]: an earlier, non-adjacent placement
    for (let j = 0; j < h.length; j++) {
      if (i > 0 && j >= 2) bestBefore = Math.max(bestBefore, prev[j - 2])
      if (h[j] !== n[i]) continue
      const here = LETTER + (isWordStart(hay, j) ? WORD_START : 0) + (j === 0 ? PREFIX : 0)
      if (i === 0) {
        row[j] = here
        continue
      }
      const adjacent = j >= 1 && prev[j - 1] !== NONE ? prev[j - 1] + CONSECUTIVE : NONE
      const from = Math.max(adjacent, bestBefore)
      if (from !== NONE) row[j] = here + from
    }
    prev = row
  }
  const best = Math.max(...prev)
  return best === NONE ? null : best
}
