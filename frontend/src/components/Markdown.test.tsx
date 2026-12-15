import { describe, it, expect } from 'vitest'
import { Profiler } from 'react'
import { render, waitFor } from '@testing-library/react'
import { Markdown } from './Markdown'
import { loadGrammar } from '../lib/highlight'
import { grammarFor } from '../lib/grammars'

// vitest blanks .css imports; the stylesheet is read as text (the way shape-and-type.test does).
const FS = 'node:fs'
const { readFileSync } = (await import(/* @vite-ignore */ FS)) as unknown as { readFileSync: (p: string, enc: string) => string }
const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))

describe('Markdown', () => {
  it('renders bold and inline code', () => {
    const { container } = render(<Markdown>{'**bold** and `code`'}</Markdown>)
    expect(container.querySelector('strong')?.textContent).toBe('bold')
    expect(container.querySelector('code')?.textContent).toBe('code')
  })

  it('renders fenced code blocks as <pre>', () => {
    const { container } = render(<Markdown>{'```\nhello world\n```'}</Markdown>)
    expect(container.querySelector('pre')).toBeTruthy()
  })

  it('renders lists', () => {
    const { container } = render(<Markdown>{'- one\n- two'}</Markdown>)
    expect(container.querySelectorAll('li')).toHaveLength(2)
  })

  it('renders links that open in a new window (never in-app)', () => {
    const { container } = render(<Markdown>{'[site](https://example.com)'}</Markdown>)
    const a = container.querySelector('a')
    expect(a?.getAttribute('href')).toBe('https://example.com')
    expect(a?.getAttribute('target')).toBe('_blank')
    expect(a?.getAttribute('rel')).toContain('noopener')
  })
})

// Direction B (16/10): prose in a reading face, code in mono. Headings have a size hierarchy — h1
// and h2 in the text colour at 1.43em and 1.14em, h3 at body size in purple — and no hash marks,
// which were a terminal device and read oddly in a proportional face.
describe('Markdown — the reading prose', () => {
  it('a heading is bold, carries no hash marks, and keeps its accessible name', () => {
    const { container, getByRole } = render(<Markdown>{'## Sådan fungerer det i dag'}</Markdown>)
    const h = getByRole('heading', { level: 2, name: 'Sådan fungerer det i dag' })
    expect(h.style.color).toBe('var(--text)')
    expect(h.style.fontSize).toBe('1.14em')
    expect(h.style.fontWeight).toBe('600')
    expect(h.textContent).toBe('Sådan fungerer det i dag')
    expect(container.textContent).not.toContain('#')
  })

  it('h1 is the largest and h3 is body size in purple', () => {
    const { getByRole } = render(<Markdown>{'# One\n\n### Three'}</Markdown>)
    const h1 = getByRole('heading', { level: 1 })
    const h3 = getByRole('heading', { level: 3 })
    expect(h1.textContent).toBe('One')
    expect(h1.style.fontSize).toBe('1.43em')
    expect(h3.style.fontSize).toBe('1em')
    expect(h3.style.color).toBe('var(--purple)')
  })

  it('prose is set in the reading face; code inside it stays mono', () => {
    const { container } = render(<Markdown>{'text'}</Markdown>)
    expect((container.firstElementChild as HTMLElement).className).toContain('prose-face')
    const css = readFileSync(HERE.replace(/components\/Markdown\.test\.tsx$/, 'index.css'), 'utf8')
    expect(css).toMatch(/--font-prose:\s*ui-sans-serif/)
    expect(css).toMatch(/\.prose-face code,\s*\.prose-face pre\s*{[^}]*var\(--font-mono\)/)
  })

  it('inline code carries no literal backticks (the typography plugin adds them by default)', () => {
    const root = render(<Markdown>{'run `npm test`'}</Markdown>).container.firstElementChild as HTMLElement
    expect(root.className).toContain('prose-code:before:content-none')
    expect(root.className).toContain('prose-code:after:content-none')
  })

  it('a table is framed: a header row on the panel, a hairline under every cell', () => {
    const { container } = render(<Markdown>{'| a | b |\n|---|---|\n| 1 | 2 |'}</Markdown>)
    const th = container.querySelector('th') as HTMLElement
    const td = container.querySelector('td') as HTMLElement
    expect(th.style.background).toBe('var(--panel)')
    expect(td.style.borderBottom).toContain('var(--border)')
    expect(td.style.padding).toBe('0.4em 0.9em')
  })

  it('bold reads as emphasis in the text colour, not a brighter shout', () => {
    const { container } = render(<Markdown>{'a **key** point'}</Markdown>)
    const b = container.querySelector('strong') as HTMLElement
    expect(b.style.color).toBe('var(--text)')
    expect(b.style.fontWeight).toBe('600')
  })

  it('body text, bullets and numbers follow the theme, not the typography plugin\'s own greys', () => {
    const { container } = render(<Markdown>{'- one'}</Markdown>)
    const root = container.firstElementChild as HTMLElement
    expect(root.style.getPropertyValue('--tw-prose-invert-body')).toBe('var(--text)')
    expect(root.style.getPropertyValue('--tw-prose-invert-bullets')).toBe('var(--faint)')
    expect(root.style.getPropertyValue('--tw-prose-invert-counters')).toBe('var(--faint)')
  })

  it('the reading variant keeps lines near 70 characters at 15px and gives paragraphs room', () => {
    const { container } = render(<Markdown reading>{'one\n\ntwo'}</Markdown>)
    const root = container.firstElementChild as HTMLElement
    expect(root.style.maxWidth).toBe('70ch')
    expect(root.style.fontSize).toBe('15px')
    expect(root.style.lineHeight).toBe('1.7')
    expect(root.className).toContain('md-reading')
    const plain = render(<Markdown>{'one'}</Markdown>).container.firstElementChild as HTMLElement
    expect(plain.style.maxWidth).toBe('')
    expect(plain.className).not.toContain('md-reading')
  })

  it('inline code is accent-2; a fenced block is not painted like it', () => {
    const { container } = render(<Markdown>{'run `npm test` then\n\n```\nnpm run build\n```'}</Markdown>)
    const codes = [...container.querySelectorAll('code')]
    const inline = codes.find((c) => c.textContent === 'npm test')!
    const block = codes.find((c) => c.closest('pre'))!
    expect(inline.style.color).toBe('var(--accent-2)')
    expect(block.style.color).toBe('')
  })

  it('a file:line reference is faint, and its words are all still there', () => {
    const { container } = render(<Markdown>{'Hele kæden kører i én proces (acme-render.js:16-56).'}</Markdown>)
    const ref = container.querySelector('[data-file-ref]') as HTMLElement
    expect(ref.textContent).toBe('acme-render.js:16-56')
    expect(ref.style.color).toBe('var(--faint)')
    expect(container.textContent).toBe('Hele kæden kører i én proces (acme-render.js:16-56).')
  })

  it('leaves references inside code and links alone', () => {
    const { container } = render(<Markdown>{'`a.py:3` and [b.py:4](https://example.com/b)'}</Markdown>)
    expect(container.querySelector('[data-file-ref]')).toBeNull()
  })
})

// Redesign A3 Task 2: highlight.js's languages are chunks of their own, loaded the first time a block
// asks for one. A block never waits for its colours, and the colours never move anything.
describe('Markdown — code blocks highlight when their language arrives', () => {
  const block = (lang: string, code: string) => '```' + lang + '\n' + code + '\n```'

  it('a block whose language has not loaded is its plain text at once, then the same element is highlighted', async () => {
    const { container } = render(<Markdown>{block('ts', 'const answer: number = 42')}</Markdown>)
    const code = container.querySelector('pre code') as HTMLElement
    // At once: the whole source, as text, in the block's own box — and already carrying the theme's
    // block class, so the padding is there before the colours are.
    expect(code.textContent).toBe('const answer: number = 42\n')
    expect(code.querySelector('span')).toBeNull()
    expect(code.className).toBe('hljs language-ts')
    await waitFor(() => expect(code.querySelector('.hljs-keyword')).not.toBeNull())
    // The same node was re-rendered, not replaced, and its text is unchanged.
    expect(container.querySelector('pre code')).toBe(code)
    expect(code.textContent).toBe('const answer: number = 42\n')
    expect(code.className).toBe('hljs language-ts')
  })

  it('a language already loaded highlights on the first render', async () => {
    await loadGrammar('typescript')
    const { container } = render(<Markdown>{block('typescript', 'let x = 1')}</Markdown>)
    expect(container.querySelector('pre code .hljs-keyword')?.textContent).toBe('let')
  })

  it('only the block that waited re-renders: another row is not touched when the language arrives', async () => {
    const renders: Record<string, number> = { waiting: 0, other: 0 }
    const count = (id: string) => { renders[id] += 1 }
    const { container } = render(
      <>
        <Profiler id="waiting" onRender={count}><Markdown>{block('py', 'def f():\n    return 1')}</Markdown></Profiler>
        {/* A block too, in a language already loaded — it listens to the same registry. */}
        <Profiler id="other" onRender={count}><Markdown>{block('ts', 'let y = 2')}</Markdown></Profiler>
      </>,
    )
    const before = { ...renders }
    await waitFor(() => expect(container.querySelector('.language-py .hljs-keyword')?.textContent).toBe('def'))
    expect(renders.other).toBe(before.other)
    expect(renders.waiting).toBeGreaterThan(before.waiting)
  })

  it('an unknown language stays plain text', async () => {
    expect(grammarFor('gdscript')).toBeNull()
    const { container } = render(<Markdown>{block('gdscript', 'func _ready():\n    pass')}</Markdown>)
    await new Promise((r) => setTimeout(r, 20))
    const code = container.querySelector('pre code') as HTMLElement
    expect(code.querySelector('span')).toBeNull()
    expect(code.textContent).toBe('func _ready():\n    pass\n')
  })

  it('a fence name loads the grammar that owns it', () => {
    expect(grammarFor('sh')).toBe('bash')
    expect(grammarFor('TSX')).toBe('typescript')
    expect(grammarFor('html')).toBe('xml')
    expect(grammarFor('python')).toBe('python')
    expect(grammarFor(null)).toBeNull()
  })
})

// A3 final review M3: a highlighted block reaches the DOM as markup (dangerouslySetInnerHTML), and the
// code in it came from a model. highlight.js escapes the source itself and emits only its own spans;
// these pin that, so a later change to highlightHtml (a raw fallback on error, say) cannot slip by.
describe('Markdown — hostile code in a block stays text', () => {
  const HOSTILE = `</code><img src=x onerror=alert(1)><script>alert(2)</script>"'&amp; <style>body{display:none}</style>`
  const block = (lang: string) => '```' + lang + '\n' + HOSTILE + '\n```'

  it.each(['html', 'javascript', 'markdown', 'css', 'bash', 'php'])('in a known language (%s), after its grammar loads', async (lang) => {
    await loadGrammar(lang)
    const { container } = render(<Markdown>{block(lang)}</Markdown>)
    const code = container.querySelector('pre code') as HTMLElement
    expect(code.querySelector('span')).not.toBeNull()  // it really went through the highlighter
    expect(container.querySelector('img, script, style, iframe')).toBeNull()
    expect(code.textContent).toBe(HOSTILE + '\n')
  })

  it('in a language Glyph has no grammar for', async () => {
    const { container } = render(<Markdown>{block('gdscript')}</Markdown>)
    await new Promise((r) => setTimeout(r, 20))
    expect(container.querySelector('img, script, style, iframe')).toBeNull()
    expect((container.querySelector('pre code') as HTMLElement).textContent).toBe(HOSTILE + '\n')
  })
})

describe('Markdown — a numbered list keeps its numbers inside the column', () => {
  // The reply's box is overflow-hidden; the plugin's 22px indent is narrower than "1. " in the
  // monospace font, so the numbers' first stroke was cut off (Waine, 26/9).
  it('indents by the widest number the list reaches', () => {
    const { container } = render(<Markdown>{'1. a\n2. b\n3. c'}</Markdown>)
    expect(container.querySelector('ol')!.style.paddingInlineStart).toBe('calc(3ch + 2px)')
  })

  it('makes room for two digits once the list reaches 10', () => {
    const md = Array.from({ length: 10 }, (_, i) => `${i + 1}. item`).join('\n')
    const { container } = render(<Markdown>{md}</Markdown>)
    expect(container.querySelector('ol')!.style.paddingInlineStart).toBe('calc(4ch + 2px)')
  })

  it('counts from where the list starts', () => {
    const { container } = render(<Markdown>{'98. a\n99. b\n100. c'}</Markdown>)
    const ol = container.querySelector('ol')!
    expect(ol.getAttribute('start')).toBe('98')
    expect(ol.style.paddingInlineStart).toBe('calc(5ch + 2px)')
  })
})
