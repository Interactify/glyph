// @vitest-environment jsdom
//
// Spec §1.1/§1.3: square corners and one typeface everywhere. jsdom's getComputedStyle does not
// resolve Tailwind's `rounded-*` utilities or `var(--radius-*)` (vitest blanks every .css import,
// and jsdom's CSSOM does not resolve custom properties on unloaded stylesheets either way) — so
// this reads what each component ACTUALLY renders (its class list, "via class") and cross-checks
// that against the @theme values in index.css's text, the same fallback themes.test.ts documents
// and uses for the same reason.
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { Button } from './Button'
import { Card } from './Card'
import { Input } from './Field'

const FS = 'node:fs'
const FS_MOD = await import(/* @vite-ignore */ FS)
const { readFileSync } = FS_MOD as unknown as { readFileSync: (p: string, enc: string) => string }
const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
const css = readFileSync(HERE.replace(/components\/ui\/shape-and-type\.test\.tsx$/, 'index.css'), 'utf8')
const html = readFileSync(HERE.replace(/frontend\/src\/components\/ui\/shape-and-type\.test\.tsx$/, 'frontend/index.html'), 'utf8')

/** The `--radius*` values declared in index.css's @theme block, e.g. `{ '--radius-md': '0' }`. */
function themeRadii(): Record<string, string> {
  const block = css.match(/@theme\s*{([\s\S]*?)\n}/)
  if (!block) throw new Error('index.css has no @theme block')
  const out: Record<string, string> = {}
  for (const m of block[1].matchAll(/(--radius(?:-[a-z0-9]+)?)\s*:\s*([^;]+);/g)) out[m[1]] = m[2].trim()
  return out
}

/** Tailwind `rounded` utility class name -> the theme variable it reads (`rounded-md` -> `--radius-md`,
 *  bare `rounded` -> `--radius`). `rounded-full` is deliberately excluded: it is not on the radius
 *  scale (spec §1.3 names status dots as the exception) and has no `--radius*` backing variable. */
function radiusVarsUsed(className: string): string[] {
  const found: string[] = []
  for (const m of className.matchAll(/(?:^|\s)rounded(-[a-z0-9]+)?(?=\s|$)/g)) {
    const suffix = m[1]
    if (suffix === '-full') continue
    found.push(suffix ? `--radius${suffix}` : '--radius')
  }
  return found
}

describe('Button/Card/Input: square corners and one typeface (spec §1.1, §1.3)', () => {
  const radii = themeRadii()

  it('index.css zeroes every --radius* the app can reference', () => {
    expect(Object.keys(radii).length).toBeGreaterThan(0)
    for (const v of Object.values(radii)) expect(v).toBe('0')
  })

  it('Button renders a rounded-* class whose theme value is 0', () => {
    const { container } = render(<Button>Go</Button>)
    const used = radiusVarsUsed(container.querySelector('button')!.className)
    expect(used.length).toBeGreaterThan(0)
    for (const name of used) expect(radii[name]).toBe('0')
  })

  it('Card renders a rounded-* class whose theme value is 0', () => {
    const { container } = render(<Card>content</Card>)
    const used = radiusVarsUsed(container.firstElementChild!.className)
    expect(used.length).toBeGreaterThan(0)
    for (const name of used) expect(radii[name]).toBe('0')
  })

  it('Input renders a rounded-* class whose theme value is 0', () => {
    const { container } = render(<Input placeholder="x" />)
    const used = radiusVarsUsed(container.querySelector('input')!.className)
    expect(used.length).toBeGreaterThan(0)
    for (const name of used) expect(radii[name]).toBe('0')
  })

  it('none of the three set a competing font-family utility — they inherit body\'s JetBrains Mono stack', () => {
    const { container: btn } = render(<Button>Go</Button>)
    const { container: card } = render(<Card>content</Card>)
    const { container: input } = render(<Input placeholder="x" />)
    for (const el of [btn.querySelector('button')!, card.firstElementChild!, input.querySelector('input')!]) {
      expect(el.className).not.toMatch(/(?:^|\s)font-sans(?=\s|$)/)
      expect(el.className).not.toMatch(/(?:^|\s)font-serif(?=\s|$)/)
    }
    // body reads the interface face, whose default (the sharp style) is the JetBrains Mono stack.
    const body = css.match(/\bbody\s*{([^}]*)}/)
    expect(body![1]).toMatch(/font-family:\s*var\(--font-ui\)/)
    expect(css).toMatch(/--font-ui:\s*"JetBrains Mono"/)
  })
})

describe('JetBrains Mono is wired in (spec §1.1)', () => {
  /** The upright @font-face's url(), as written in index.css. */
  function uprightFontUrl(): string {
    const rules = [...css.matchAll(/@font-face\s*{([^}]*)}/g)].map((m) => m[1])
    const upright = rules.find((r) => /font-style:\s*normal;/.test(r))
    const url = upright?.match(/url\("([^"]+)"\)/)
    if (!url) throw new Error('index.css has no upright @font-face url')
    return url[1]
  }
  // What the browser actually requests for each: both resolved the same way against the same base.
  const resolve = (href: string) => new URL(href, 'http://glyph.local/').href

  it('the preload asks for exactly the file the @font-face requests, so it is fetched once', () => {
    const link = html.match(/<link\s+rel="preload"[^>]*>/)
    expect(link).not.toBeNull()
    const href = link![0].match(/href="([^"]+)"/)![1]
    expect(resolve(href)).toBe(resolve(uprightFontUrl()))
    // The build percent-encodes brackets in the CSS but not in the HTML — so no brackets anywhere.
    for (const s of [href, uprightFontUrl(), html, css]) expect(s).not.toMatch(/\[wght\]|%5Bwght%5D/i)
  })

  it('the file the two name is shipped', () => {
    const { existsSync } = (FS_MOD as unknown as { existsSync: (p: string) => boolean })
    const pub = HERE.replace(/src\/components\/ui\/shape-and-type\.test\.tsx$/, 'public')
    expect(existsSync(pub + uprightFontUrl())).toBe(true)
    expect(existsSync(pub + '/fonts/JetBrainsMono-Variable-Italic.woff2')).toBe(true)
  })

  it('index.html preloads the upright variable font', () => {
    const link = html.match(/<link\s+rel="preload"[^>]*>/)
    expect(link).not.toBeNull()
    expect(link![0]).toMatch(/href="\/fonts\/JetBrainsMono-Variable\.woff2"/)
    expect(link![0]).toMatch(/as="font"/)
    expect(link![0]).toMatch(/type="font\/woff2"/)
    expect(link![0]).toMatch(/crossorigin/)
  })
})
