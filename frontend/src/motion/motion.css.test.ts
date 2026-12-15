import { describe, it, expect } from 'vitest'
// Spec §2 as a test: the catalogue exists, it animates only what the compositor can, and the
// person's motion choice turns it down. Read from disk as text (jsdom runs no CSS animations, and vitest
// blanks every .css import, even ?raw); the tsconfig is a browser one, so fs is reached untyped — the
// same way themes.test.ts reads index.css.
const FS = 'node:fs'
const { readFileSync } = (await import(/* @vite-ignore */ FS)) as { readFileSync: (p: string, enc: string) => string }
const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
const css = readFileSync(HERE.replace(/motion\.css\.test\.ts$/, 'motion.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')

/** name → body of every @keyframes block. */
function keyframes(): Record<string, string> {
  const out: Record<string, string> = {}
  const re = /@keyframes\s+([\w-]+)\s*\{/g
  let m: RegExpExecArray | null
  while ((m = re.exec(css))) {
    let depth = 1, i = re.lastIndex
    while (depth && i < css.length) { if (css[i] === '{') depth++; else if (css[i] === '}') depth--; i++ }
    out[m[1]] = css.slice(re.lastIndex, i - 1)
  }
  return out
}

/** Every rule's selector list and body outside @keyframes (flat enough for this file). */
function rules(): Array<{ sel: string; body: string }> {
  const flat = css.replace(/@keyframes\s+[\w-]+\s*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, '')
  const out: Array<{ sel: string; body: string }> = []
  const re = /([^{}]+)\{([^{}]*)\}/g
  let m: RegExpExecArray | null
  while ((m = re.exec(flat))) out.push({ sel: m[1].trim(), body: m[2] })
  return out
}

const CATALOGUE = ['g-boot', 'g-arrive', 'g-blink', 'g-scan', 'g-eq', 'g-pulse', 'g-press', 'g-glitch-in', 'g-done', 'g-burst', 'g-fail', 'g-wait']
const CLASSES = ['g-boot', 'g-arrive', 'g-scan', 'g-pulse', 'g-press', 'g-wait', 'g-done', 'g-fail', 'g-glitch-in', 'g-cursor', 'g-eq', 'g-fill', 'g-blink', 'g-row', 'g-drawer']
const COMPOSITOR = new Set(['transform', 'opacity', 'clip-path', 'background-position'])

describe('motion.css', () => {
  it('is read for real (a blank file would pass every rule below vacuously)', () => {
    expect(Object.keys(keyframes()).length).toBeGreaterThanOrEqual(10)
    expect(rules().length).toBeGreaterThanOrEqual(20)
  })

  it('has a g-* keyframe for every catalogue entry that animates', () => {
    const names = Object.keys(keyframes())
    for (const k of CATALOGUE.filter((k) => k !== 'g-press')) expect(names, k).toContain(k)
    for (const n of names) expect(n.startsWith('g-'), n).toBe(true)
  })

  it('has a utility class for every catalogue entry, so later work applies motion by class', () => {
    for (const c of CLASSES) expect(css, c).toMatch(new RegExp(`\\.${c}\\b`))
  })

  it('animates only compositor properties (background-position only for the scan)', () => {
    for (const [name, body] of Object.entries(keyframes())) {
      const props = [...body.matchAll(/([a-z-]+)\s*:/g)].map((m) => m[1])
      for (const p of props) {
        expect(COMPOSITOR.has(p), `${name} animates ${p}`).toBe(true)
        if (p === 'background-position') expect(name).toBe('g-scan')
      }
    }
  })

  it('transitions only compositor properties', () => {
    for (const { sel, body } of rules()) {
      const t = body.match(/transition\s*:([^;]+)/)
      if (!t || /none/.test(t[1])) continue
      for (const part of t[1].split(',')) {
        const prop = part.trim().split(/\s+/)[0]
        // `translate` is the compositor's transform by another name (Tailwind 4's translate-x-*).
        expect(['transform', 'translate', 'opacity', 'background-color', 'color', 'border-color'], `${sel}: ${prop}`).toContain(prop)
      }
    }
  })

  it('every timed rule is stepped, apart from the scan band, the pulse and the soft style', () => {
    for (const { sel, body } of rules()) {
      const a = body.match(/(?:animation|transition)\s*:([^;]+)/g) ?? []
      for (const decl of a) {
        if (/:\s*none/.test(decl)) continue
        if (sel.includes('g-scan') || sel.includes('g-pulse')) continue
        // The Calm themes ease the same moments on purpose: an everyday tool, not a game.
        if (sel.startsWith('html[data-style="soft"]')) continue
        expect(decl, sel).toMatch(/steps\(/)
      }
    }
  })

  it('the soft style eases the overlay entrance and drops the row nudge, and reduced motion still wins', () => {
    const soft = rules().filter((r) => r.sel.startsWith('html[data-style="soft"]'))
    expect(soft.find((r) => r.sel.includes('.g-glitch-in'))?.body).toMatch(/animation\s*:\s*g-soft-in[^;]*ease-out/)
    expect(soft.find((r) => r.sel.endsWith('.g-row:hover'))?.body).toMatch(/transform\s*:\s*none/)
    // Same specificity as the person's choice, so it must come first for reduced/off to override it.
    const i = css.indexOf('html[data-style="soft"]')
    const j = css.indexOf('html[data-motion="reduced"]')
    expect(i).toBeGreaterThan(-1)
    expect(i).toBeLessThan(j)
  })

  it('a running session is three pixels lighting in turn — not an equalizer that reads as sound', () => {
    const kid = rules().find((r) => r.sel === '.g-eq > *')
    expect(kid?.body).not.toMatch(/scaleY|transform-origin/)     // no bars growing like a level meter
    expect(kid?.body).toMatch(/animation\s*:[^;]*g-eq/)
    expect(kid?.body).toMatch(/opacity/)
    expect(kid?.body).toMatch(/width\s*:\s*3px/)
    expect(kid?.body).toMatch(/height\s*:\s*3px/)                // square pixels, all the same size
  })

  it('the pulse ring grows smoothly — the person asked for it flowing, not stepped', () => {
    const pulse = rules().find((r) => r.sel === '.g-pulse::after')
    const decl = pulse?.body.match(/animation\s*:([^;]+)/)?.[1] ?? ''
    expect(decl).toMatch(/g-pulse/)
    expect(decl).not.toMatch(/steps\(/)
    expect(decl).toMatch(/cubic-bezier|ease/)
  })

  it('the progress fill is scaleX of --g-fill from the left, never a width', () => {
    const fill = rules().find((r) => r.sel === '.g-fill')
    expect(fill?.body).toMatch(/transform\s*:\s*scaleX\(var\(--g-fill,\s*0\)\)/)
    expect(fill?.body).toMatch(/transform-origin\s*:\s*left/)
    expect(fill?.body).not.toMatch(/(^|[^-])width\s*:/)
  })

  it('reduced stops every loop and makes entrances instant; off stops everything', () => {
    const reduced = rules().filter((r) => r.sel.includes('data-motion="reduced"') || r.sel.includes("data-motion='reduced'"))
    const gated = reduced.map((r) => r.sel).join(' ')
    for (const c of ['g-boot', 'g-arrive', 'g-glitch-in', 'g-done', 'g-scan', 'g-eq', 'g-pulse', 'g-cursor', 'g-blink', 'g-wait', 'g-fail', 'g-fill', 'g-row', 'g-drawer']) {
      expect(gated, c).toContain(`.${c}`)
    }
    expect(reduced.some((r) => /animation\s*:\s*none/.test(r.body))).toBe(true)
    const off = rules().filter((r) => r.sel.includes('data-motion="off"'))
    expect(off.some((r) => /\*/.test(r.sel) && /animation\s*:\s*none\s*!important/.test(r.body) && /transition\s*:\s*none\s*!important/.test(r.body))).toBe(true)
  })

  it('no infinite loop is left running under reduced: every infinite rule is gated', () => {
    const reducedSel = rules().filter((r) => r.sel.includes('data-motion="reduced"')).map((r) => r.sel).join(' ')
    for (const { sel, body } of rules()) {
      if (!/infinite/.test(body)) continue
      for (const s of sel.split(',')) {
        const cls = s.match(/\.g-[\w-]+/)?.[0]
        expect(cls, s).toBeTruthy()
        expect(reducedSel, `${s} loops under reduced`).toContain(cls!)
      }
    }
  })

  // The loops that predate the motion module — the thinking shimmer (index.css) and Tailwind's
  // pulse/bounce/ping — must obey the choice too, or "reduced" still loops across half the app. A
  // spinner (animate-spin) is left alone on purpose: it says "busy", which is state, not decoration.
  it('reduced and off stop the legacy loops: the shimmer and Tailwind pulse/bounce/ping', () => {
    const LEGACY = ['glyph-shimmer', 'animate-pulse', 'animate-bounce', 'animate-ping']
    for (const level of ['reduced', 'off']) {
      for (const cls of LEGACY) {
        const hit = rules().some(({ sel, body }) =>
          sel.split(/,(?![^(]*\))/).some((s) => s.trim().startsWith(`html[data-motion="${level}"]`) && s.includes(`.${cls}`))
          && /animation\s*:\s*none/.test(body))
        expect({ level, cls, stopped: hit }).toEqual({ level, cls, stopped: true })
      }
    }
    const reducedSel = rules().filter((r) => r.sel.includes('data-motion="reduced"')).map((r) => r.sel).join(' ')
    expect(reducedSel).not.toContain('animate-spin')
  })

  // The shell's regions boot with it (Task 4). A fill that KEPT the end frame would leave
  // clip-path: inset(0) on the status bar and the sidebar for good — clipping the bill that opens
  // upward out of the bar, and any fixed drawer inside a booted region.
  it('the boot leaves no clip behind once the region is revealed', () => {
    const boot = rules().find((r) => r.sel === '.g-boot')
    expect(boot?.body).toMatch(/animation\s*:[^;]*\bbackwards\b/)
    expect(boot?.body).not.toMatch(/animation\s*:[^;]*\b(both|forwards)\b/)
  })

  // Final review M2: the same for the overlays. Kept, the end frame's transform + clip-path clipped
  // a full-width menu item's focus outline and made every overlay a containing block for fixed children.
  it('the overlay entrance leaves no transform or clip behind', () => {
    const glitch = rules().find((r) => r.sel === '.g-glitch-in')
    expect(glitch?.body).toMatch(/animation\s*:[^;]*\bbackwards\b/)
    expect(glitch?.body).not.toMatch(/animation\s*:[^;]*\b(both|forwards)\b/)
  })
})
