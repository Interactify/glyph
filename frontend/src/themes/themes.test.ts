import { ANSI_ROLES, DEFAULT_THEME_ID, THEMES, THEME_INVARIANT, TOKEN_NAMES, applyTheme } from './index'

// index.css is read from disk: vitest blanks every .css import (even ?raw and import.meta.glob), and this
// project's tsconfig is a browser one — no Node types — so the fs module is reached untyped. The path is
// cut from import.meta.url by hand: Vite rewrites `new URL(…, import.meta.url)` into a served asset path.
const FS = 'node:fs'
const { readFileSync } = (await import(/* @vite-ignore */ FS)) as { readFileSync: (p: string, enc: string) => string }
const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
const css = readFileSync(HERE.replace(/themes\/themes\.test\.ts$/, 'index.css'), 'utf8')

// WCAG 2.x relative luminance + contrast ratio, implemented here so the check needs no dependency.
function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

/** The custom properties declared in the first `:root { … }` block of index.css. */
function rootDeclarations(): Record<string, string> {
  const block = css.match(/:root\s*{([\s\S]*?)\n}/)
  if (!block) throw new Error('index.css has no :root block')
  const body = block[1].replace(/\/\*[\s\S]*?\*\//g, '')
  const out: Record<string, string> = {}
  for (const m of body.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)) out[m[1]] = m[2].trim()
  return out
}

const HEX = /^#[0-9a-f]{6}$/

describe('contrast()', () => {
  it('matches the WCAG reference points', () => {
    expect(contrast('#000000', '#ffffff')).toBeCloseTo(21, 5)
    expect(contrast('#777777', '#777777')).toBe(1)
    // The published WCAG example: #767676 on white is the lightest grey that passes AA (4.54).
    expect(contrast('#767676', '#ffffff')).toBeCloseTo(4.54, 2)
  })
})

describe('themes', () => {
  it('ships the eight themes, Tokyo Night first and default', () => {
    expect(THEMES.map((t) => t.id)).toEqual([
      'tokyo-night', 'catppuccin-latte', 'catppuccin-mocha', 'gruvbox-dark', 'nord', 'rose-pine', 'calm-dark', 'calm-light',
    ])
    expect(DEFAULT_THEME_ID).toBe('tokyo-night')
    expect(THEMES.find((t) => t.id === 'catppuccin-latte')!.dark).toBe(false)
  })

  it.each(THEMES.map((t) => [t.id, t] as const))('%s has every token and every ANSI role as hex', (_id, theme) => {
    expect(Object.keys(theme.tokens).sort()).toEqual([...TOKEN_NAMES].sort())
    for (const v of Object.values(theme.tokens)) expect(v).toMatch(HEX)
    expect(Object.keys(theme.ansi).sort()).toEqual([...ANSI_ROLES].sort())
    expect(ANSI_ROLES).toHaveLength(16)
    for (const v of Object.values(theme.ansi)) expect(v).toMatch(HEX)
    expect(typeof theme.name).toBe('string')
  })

  it.each(THEMES.map((t) => [t.id, t] as const))('%s: text tokens reach 4.5:1 on every surface, accent 3:1', (_id, theme) => {
    const k = theme.tokens
    for (const surface of ['--bg', '--panel', '--sidebar']) {
      for (const text of ['--text', '--muted', '--faint']) {
        expect({ text, surface, ratio: contrast(k[text], k[surface]) >= 4.5 }).toEqual({ text, surface, ratio: true })
      }
    }
    expect(contrast(k['--on-accent'], k['--accent'])).toBeGreaterThanOrEqual(4.5)
    expect(contrast(k['--accent'], k['--bg'])).toBeGreaterThanOrEqual(3)
  })

  // --accent, --accent-2 and --purple are painted as TEXT (links, the context label, sub-agent
  // names, headings in prose) on every surface, not only as fills — so they are held to text
  // contrast. --accent is also the keyboard focus ring (index.css :focus-visible), a non-text
  // indicator: 3:1 against every surface it can sit on (WCAG 1.4.11).
  it.each(THEMES.map((t) => [t.id, t] as const))('%s: accent, accent-2 and purple reach 4.5:1 as text; the accent ring 3:1', (_id, theme) => {
    const k = theme.tokens
    for (const surface of ['--bg', '--panel', '--sidebar']) {
      for (const colour of ['--accent', '--accent-2', '--purple']) {
        expect({ colour, surface, ratio: contrast(k[colour], k[surface]) >= 4.5 }).toEqual({ colour, surface, ratio: true })
      }
      expect({ ring: '--accent', surface, ratio: contrast(k['--accent'], k[surface]) >= 3 })
        .toEqual({ ring: '--accent', surface, ratio: true })
    }
  })

  // Redesign A2 put text on surfaces the checks above never covered: the selected / hovered row
  // (--accent-soft, --border), the rail and the composer field (--rail), the danger banner and the
  // warn decision button. Every pair it paints, written out with where it is painted, so a screen
  // that adds a pair adds it here (final review I4). A pair that failed in a theme was fixed by
  // lifting a token within its family (see that theme's `notes`) or by painting a passing one — the
  // selected rows' secondary text is --muted, never --faint, because --faint on --accent-soft is
  // below 4.5:1 in every theme.
  const A2_PAIRS: [text: string, surface: string, where: string][] = [
    ['--text', '--accent-soft', '⌘K selected row; active project row; Gauntlet chip; unread Inbox title; pill hovered'],
    ['--muted', '--accent-soft', '⌘K selected row shortcut; / list selected hint; pill ×; unread Inbox body and subline; SC item hovered'],
    ['--accent', '--accent-soft', '/ list selected command; Improve and Steward chips; "new session" hovered'],
    ['--accent-2', '--accent-soft', 'Pill that is on; composer status pills; session category; Components filter on; SC branch hovered'],
    ['--text', '--border', 'RowMenu and TabMenu items hovered / focused; sidebar rows hovered; selected project in another view'],
    ['--danger', '--border', 'RowMenu danger item hovered / focused'],
    ['--danger', '--accent-soft', 'the source-control item\'s "error" word, hovered'],
    ['--danger', '--sidebar', 'the source-control item\'s "error" word in the status bar'],
    ['--muted', '--sidebar', 'the status bar\'s items'],
    ['--text', '--rail', 'the rail; the composer field; the / list; an approval\'s command'],
    ['--muted', '--rail', 'the rail\'s secondary lines'],
    ['--faint', '--rail', 'the composer placeholder; / list hints; the rail\'s faint lines'],
    ['--accent', '--rail', 'the composer\'s › prompt; / list commands'],
    ['--accent-2', '--rail', 'names in the rail'],
    ['--danger', '--danger-bg', 'error banners (g-fail); a danger button hovered'],
    ['--bg', '--warn', 'the warn decision button on a waiting card'],
    ['--on-accent', '--accent', 'the primary button'],
  ]
  it.each(THEMES.map((t) => [t.id, t] as const))('%s: every text/surface pair redesign A2 paints reaches 4.5:1', (_id, theme) => {
    const k = theme.tokens
    const failing = A2_PAIRS
      .map(([text, surface, where]) => ({ text, surface, where, ratio: Number(contrast(k[text], k[surface]).toFixed(2)) }))
      .filter((p) => p.ratio < 4.5)
    expect(failing).toEqual([])
  })

  it('the focus ring is the solid accent — an alpha ring would fall below the 3:1 the themes are held to', () => {
    const rule = css.match(/(?:^|\n):focus-visible\s*{([^}]*)}/)
    expect(rule).not.toBeNull()
    expect(rule![1]).toMatch(/outline:\s*2px solid var\(--accent\);/)
    expect(rule![1]).not.toMatch(/color-mix|transparent|rgba/)
  })

  it.each(THEMES.map((t) => [t.id, t] as const))(
    '%s: status colours used as text reach 4.5:1 on --bg and --panel, --on-accent on --accent, --danger on its buttons',
    (_id, theme) => {
      const k = theme.tokens
      // --success/--warn/--danger/--info are painted straight as text (verify status pills, error
      // banners, "failed"/"ok" labels — never only as a border or a background tint).
      for (const status of ['--success', '--warn', '--danger', '--info']) {
        for (const surface of ['--bg', '--panel']) {
          expect({ status, surface, ratio: contrast(k[status], k[surface]) >= 4.5 })
            .toEqual({ status, surface, ratio: true })
        }
      }
      expect(contrast(k['--on-accent'], k['--accent'])).toBeGreaterThanOrEqual(4.5)
      // The Stop button (and every other danger button) paints --danger as its own label text on
      // top of --danger-btn / --danger-btn-hover.
      for (const bg of ['--danger-btn', '--danger-btn-hover']) {
        expect({ bg, ratio: contrast(k['--danger'], k[bg]) >= 4.5 }).toEqual({ bg, ratio: true })
      }
    },
  )

  it('index.css declares every token, and every :root token is either themed or a named invariant', () => {
    const declared = Object.keys(rootDeclarations())
    for (const name of TOKEN_NAMES) expect(declared).toContain(name)
    for (const name of declared) {
      expect({ name, known: TOKEN_NAMES.includes(name) || THEME_INVARIANT.includes(name) })
        .toEqual({ name, known: true })
    }
    // An invariant never carries a colour literal of its own — it would not follow the theme.
    for (const name of THEME_INVARIANT) expect(rootDeclarations()[name]).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(/i)
  })

  it('the :root defaults ARE Tokyo Night, so the first paint before JS is already right', () => {
    const root = rootDeclarations()
    const tokyo = THEMES.find((t) => t.id === 'tokyo-night')!
    for (const [name, value] of Object.entries(tokyo.tokens)) expect({ name, value: root[name] }).toEqual({ name, value })
  })

  it('--shadow-card is none — every consumer already has a 1px border, so a ring only doubles it', () => {
    const shadow = rootDeclarations()['--shadow-card']
    expect(shadow).toBe('none')
  })

  it('the Tailwind radius scale is 0 and the body uses the mono stack (by default — the sharp style)', () => {
    const theme = css.match(/@theme\s*{([\s\S]*?)\n}/)
    expect(theme).not.toBeNull()
    const radii = [...theme![1].matchAll(/(--radius(?:-[a-z0-9]+)?)\s*:\s*([^;]+);/g)]
    expect(radii.map((m) => m[1]).sort()).toEqual(
      ['--radius', '--radius-2xl', '--radius-3xl', '--radius-4xl', '--radius-lg', '--radius-md', '--radius-sm',
        '--radius-xl', '--radius-xs'].sort(),
    )
    for (const m of radii) expect(m[2].trim()).toBe('0')
    const body = css.match(/\bbody\s*{([^}]*)}/)
    expect(body![1]).toMatch(/font-family:\s*var\(--font-ui\);/)
    expect(rootDeclarations()['--font-ui']).toBe('"JetBrains Mono", ui-monospace, "SF Mono", Menlo, monospace')
  })

  // The Calm themes are the soft style: rounded corners and the sans-serif interface face, keyed off
  // <html data-style="soft">. Every other theme stays sharp, so the default look never moves.
  it('only the Calm themes are soft; every other theme is sharp', () => {
    expect(THEMES.filter((t) => t.style === 'soft').map((t) => t.id)).toEqual(['calm-dark', 'calm-light'])
    expect(THEMES.find((t) => t.id === 'calm-light')!.dark).toBe(false)
    applyTheme('calm-dark')
    expect(document.documentElement.dataset.style).toBe('soft')
    applyTheme('nord')
    expect(document.documentElement.dataset.style).toBe('sharp')
    applyTheme('no-such-theme')
    expect(document.documentElement.dataset.style).toBe('sharp')
  })

  it('the soft style rounds the whole radius scale and swaps the interface face, nothing else', () => {
    const block = css.match(/:root\[data-style="soft"\]\s*{([\s\S]*?)\n}/)
    expect(block).not.toBeNull()
    const body = block![1].replace(/\/\*[\s\S]*?\*\//g, '')
    expect(body).toMatch(/--font-ui:\s*var\(--font-prose\);/)
    for (const name of ['--radius', '--radius-xs', '--radius-sm', '--radius-md', '--radius-lg', '--radius-xl']) {
      const m = body.match(new RegExp(`${name}:\\s*([0-9]+)px;`))
      expect({ name, rounded: !!m && Number(m[1]) > 0 }).toEqual({ name, rounded: true })
    }
    // The machine voice stays mono in every style.
    expect(body).not.toMatch(/--font-mono\s*:/)
  })

  it('ships JetBrains Mono as two @font-face rules (normal + italic), variable weight, swapped in', () => {
    const rules = [...css.matchAll(/@font-face\s*{([^}]*)}/g)].map((m) => m[1])
    expect(rules).toHaveLength(2)
    for (const rule of rules) {
      expect(rule).toMatch(/font-family:\s*"JetBrains Mono";/)
      expect(rule).toMatch(/font-weight:\s*100 800;/)
      expect(rule).toMatch(/font-display:\s*swap;/)
    }
    const normal = rules.find((r) => /font-style:\s*normal;/.test(r))!
    const italic = rules.find((r) => /font-style:\s*italic;/.test(r))!
    expect(normal).toMatch(/url\("\/fonts\/JetBrainsMono-Variable\.woff2"\)/)
    expect(italic).toMatch(/url\("\/fonts\/JetBrainsMono-Variable-Italic\.woff2"\)/)
    // No brackets: the build percent-encodes them (%5Bwght%5D) and the preload's literal [wght]
    // then never matches the request the CSS makes, so the font was fetched twice.
    for (const rule of rules) expect(rule).not.toMatch(/[[\]]|%5B|%5D/i)
  })
})

describe('applyTheme', () => {
  const root = document.documentElement
  afterEach(() => {
    root.removeAttribute('data-theme')
    root.removeAttribute('style')
  })

  it('sets data-theme and writes every token on <html>', () => {
    const latte = THEMES.find((t) => t.id === 'catppuccin-latte')!
    expect(applyTheme('catppuccin-latte').id).toBe('catppuccin-latte')
    expect(root.dataset.theme).toBe('catppuccin-latte')
    for (const [name, value] of Object.entries(latte.tokens)) expect(root.style.getPropertyValue(name)).toBe(value)
    expect(root.style.colorScheme).toBe('light')
  })

  it('switching themes replaces every token — nothing of the previous theme lingers', () => {
    applyTheme('catppuccin-latte')
    applyTheme('nord')
    const nord = THEMES.find((t) => t.id === 'nord')!
    for (const [name, value] of Object.entries(nord.tokens)) expect(root.style.getPropertyValue(name)).toBe(value)
    expect(root.style.colorScheme).toBe('dark')
  })

  it('an unknown or missing id falls back to Tokyo Night', () => {
    expect(applyTheme('no-such-theme').id).toBe('tokyo-night')
    expect(root.dataset.theme).toBe('tokyo-night')
    expect(applyTheme(undefined).id).toBe('tokyo-night')
  })
})
