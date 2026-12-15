/**
 * file:line references in Glyph's prose — `render.js:16-56`, `src/lib/api.ts:120:4`.
 *
 * The artboard paints them in --faint: they are the evidence under a sentence, not the sentence. The
 * pattern needs a file extension that starts with a letter, so an address with a port
 * (`localhost:5173`, `10.0.0.4:22`), a time (`12:30`) or a ratio (`3:1`) is never taken for a file.
 */
const REF = /(?<![\w./@:-])(?:[\w.-]+\/)*[\w-][\w.-]*\.[A-Za-z][A-Za-z0-9]{0,7}:\d+(?:-\d+)?(?::\d+)?(?![\w/])/g

export type TextPart = { text: string; ref: boolean }

/** The text cut into plain runs and references, in order; joined back they are the text unchanged. */
export function splitFileRefs(text: string): TextPart[] {
  const out: TextPart[] = []
  let last = 0
  for (const m of text.matchAll(REF)) {
    const at = m.index ?? 0
    if (at > last) out.push({ text: text.slice(last, at), ref: false })
    out.push({ text: m[0], ref: true })
    last = at + m[0].length
  }
  if (last < text.length || out.length === 0) out.push({ text: text.slice(last), ref: false })
  return out
}

// ── a rehype plugin over react-markdown's tree (hast), without the hast types as a dependency ──

type HNode = { type: string; tagName?: string; value?: string; children?: HNode[]; properties?: Record<string, unknown> }

// Inside these a reference is already something else: code is code, a link is a link.
const SKIP = new Set(['code', 'pre', 'a'])

function walk(node: HNode) {
  if (!node.children) return
  const next: HNode[] = []
  let changed = false
  for (const child of node.children) {
    if (child.type === 'text' && child.value) {
      const parts = splitFileRefs(child.value)
      if (parts.length === 1 && !parts[0].ref) { next.push(child); continue }
      changed = true
      for (const p of parts) {
        next.push(p.ref
          ? { type: 'element', tagName: 'span',
              properties: { dataFileRef: '', style: 'color: var(--faint)' },
              children: [{ type: 'text', value: p.text }] }
          : { type: 'text', value: p.text })
      }
      continue
    }
    if (child.type === 'element' && child.tagName && SKIP.has(child.tagName)) { next.push(child); continue }
    walk(child)
    next.push(child)
  }
  if (changed) node.children = next
}

/** rehype plugin: wrap each file:line reference in a faint `<span data-file-ref>`. */
export function rehypeFileRefs() {
  return (tree: HNode) => { walk(tree) }
}
