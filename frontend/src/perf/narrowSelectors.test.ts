import { describe, expect, it } from 'vitest'
/**
 * Narrow subscriptions, as a lint (redesign A3 Task 4). A component that subscribes to the whole
 * per-session store, or to a whole session's slice, re-renders on every streamed token — the slice
 * changes with each one — whatever it actually shows. Every subscriber to sessionState, the composer
 * and the rail selects the fields it shows (with useShallow where the answer is an object).
 *
 * Read from disk as text; the tsconfig is a browser one, so fs is reached untyped (motion.css.test.ts).
 */
const FS = 'node:fs'
type Dirent = { name: string; isDirectory: () => boolean }
const fs = (await import(/* @vite-ignore */ FS)) as {
  readFileSync: (p: string, enc: string) => string
  readdirSync: (p: string, o: { withFileTypes: true }) => Dirent[]
}
const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
const SRC = HERE.replace(/perf\/narrowSelectors\.test\.ts$/, '')

const STORES = ['useSessionState', 'useComposer', 'useRail'] as const

/** Every call `name(…)` in `text`, as the text between its parentheses (balanced). */
function calls(text: string, name: string): string[] {
  const out: string[] = []
  const re = new RegExp(`\\b${name}\\(`, 'g')
  let m: RegExpExecArray | null
  while ((m = re.exec(text))) {
    let depth = 1
    let i = m.index + m[0].length
    const start = i
    for (; i < text.length && depth > 0; i++) {
      if (text[i] === '(') depth++
      else if (text[i] === ')') depth--
    }
    out.push(text.slice(start, i - 1))
  }
  return out
}

/** Strip the outer parentheses around an expression, as many as enclose all of it. */
function unwrap(expr: string): string {
  let e = expr.trim()
  while (e.startsWith('(') && e.endsWith(')')) {
    let depth = 0
    let whole = true
    for (let i = 0; i < e.length; i++) {
      if (e[i] === '(') depth++
      else if (e[i] === ')') depth--
      if (depth === 0 && i < e.length - 1) { whole = false; break }
    }
    if (!whole) break
    e = e.slice(1, -1).trim()
  }
  return e
}

/** Why the subscription `store(arg)` takes more than it shows, or null when it is narrow. */
function wideSelector(store: string, arg: string): string | null {
  const a = arg.replace(/\s+/g, ' ').trim()
  if (a === '') return 'the whole store (no selector)'
  const fn = /^\(?\s*(\w+)\s*(?::[^)]*)?\)?\s*=>\s*([\s\S]*)$/.exec(a)
  if (!fn) return null  // useShallow(…), a named selector: judged where it is written
  const [, p, rawBody] = fn
  const body = unwrap(rawBody)
  const P = p.replace(/\$/g, '\\$')
  if (body === p) return 'the whole store (identity selector)'
  if (store === 'useSessionState') {
    if (new RegExp(`^${P}\\.slices$`).test(body)) return 'every session\'s slice'
    // `s.slices[id]`, `id ? s.slices[id] : undefined`, `s.slices[id] ?? EMPTY_SLICE`, `s.get(id)`
    if (new RegExp(`^(?:[^?]*\\?\\s*)?${P}\\.slices\\[[^\\]]+\\](?:\\s*\\?\\?\\s*\\w+)?(?:\\s*:\\s*(?:undefined|null))?$`).test(body)) {
      return 'a whole session slice'
    }
    if (new RegExp(`^${P}\\.get\\([^)]*\\)$`).test(body)) return 'a whole session slice'
  }
  if (store === 'useComposer' && new RegExp(`^${P}\\.bySession$`).test(body)) return 'every session\'s choices'
  return null
}

function sources(dir: string): string[] {
  const out: string[] = []
  for (const d of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = `${dir}${dir.endsWith('/') ? '' : '/'}${d.name}`
    if (d.isDirectory()) out.push(...sources(p))
    else if (/\.(ts|tsx)$/.test(d.name) && !/\.test\.tsx?$/.test(d.name)) out.push(p)
  }
  return out
}

describe('the lint itself', () => {
  it.each([
    ['useSessionState', '(s) => s'],
    ['useSessionState', 'state => state'],
    ['useSessionState', ''],
    ['useSessionState', '(s) => s.slices'],
    ['useSessionState', '(s) => (sessionId ? s.slices[sessionId] : undefined)'],
    ['useSessionState', '(s) => s.slices[id] ?? EMPTY_SLICE'],
    ['useSessionState', '(st) => st.get(sessionId)'],
    ['useComposer', '(s) => s'],
    ['useComposer', '(s) => s.bySession'],
    ['useRail', ''],
    ['useRail', '(s) => s'],
  ])('flags %s(%s)', (store, arg) => {
    expect(wideSelector(store, arg)).not.toBeNull()
  })

  it.each([
    ['useSessionState', '(s) => ((sessionId ? s.slices[sessionId] : undefined) ?? EMPTY_SLICE).activity'],
    ['useSessionState', '(s) => s.get(sessionId).files'],
    ['useSessionState', '(st) => (open && sessionId ? st.slices[sessionId]?.activity : undefined)'],
    ['useSessionState', 'useShallow((s) => { const x = s.slices[id]; return { a: x.a } })'],
    ['useComposer', '(s) => choicesOf(s, sessionId).effort'],
    ['useRail', '(s) => s.open'],
    ['useRail', '(s) => s.setOpen'],
  ])('passes %s(%s)', (store, arg) => {
    expect(wideSelector(store, arg)).toBeNull()
  })

  it('finds the subscriptions it is meant to judge', () => {
    const all = sources(SRC).flatMap((f) => STORES.flatMap((st) => calls(fs.readFileSync(f, 'utf8'), st)))
    // Not a vacuous pass: the app really subscribes to these stores in many places.
    expect(all.length).toBeGreaterThan(20)
  })
})

describe('every subscriber selects only what it shows', () => {
  it('no component subscribes to a whole store or a whole session slice', () => {
    const wide: string[] = []
    for (const file of sources(SRC)) {
      const text = fs.readFileSync(file, 'utf8')
      for (const store of STORES) {
        for (const arg of calls(text, store)) {
          const why = wideSelector(store, arg)
          if (why) wide.push(`${file.slice(SRC.length)}: ${store}(${arg.replace(/\s+/g, ' ').trim()}) — ${why}`)
        }
      }
    }
    expect(wide).toEqual([])
  })
})
