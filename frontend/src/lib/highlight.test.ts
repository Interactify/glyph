// Every language that was highlighted before A3 is highlighted after it (ledger ruling, carried to the
// final fix). Before, rehype-highlight registered lowlight's "common" set up front; A3 Task 2 moved the
// grammars into lazy chunks and kept 19 of the 37. Lazy chunks cost the entry nothing, so the map now
// covers the whole set — each fence name, each alias, and the languages a grammar embeds.
import { describe, expect, it } from 'vitest'
import hljs from 'highlight.js/lib/core'
import type { LanguageFn } from 'highlight.js'
import { highlightHtml, loadGrammar } from './highlight'
import { GRAMMARS, grammarFor } from './grammars'

// lowlight's lib/common.js as rehype-highlight 7 shipped it (37 grammars): highlight.js's own
// lib/common.js plus arduino. Spelled out here so the pin outlives the rehype-highlight dependency.
const FORMER_COMMON = [
  'arduino', 'bash', 'c', 'cpp', 'csharp', 'css', 'diff', 'go', 'graphql', 'ini', 'java', 'javascript',
  'json', 'kotlin', 'less', 'lua', 'makefile', 'markdown', 'objectivec', 'perl', 'php', 'php-template',
  'plaintext', 'python', 'python-repl', 'r', 'ruby', 'rust', 'scss', 'shell', 'sql', 'swift', 'typescript',
  'vbnet', 'wasm', 'xml', 'yaml',
]

const FS = 'node:fs'
const { readFileSync } = (await import(/* @vite-ignore */ FS)) as { readFileSync: (p: string, enc: string) => string }
const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, ''))
const hljsCommon = readFileSync(HERE.replace(/src\/lib\/highlight\.test\.ts$/, 'node_modules/highlight.js/lib/common.js'), 'utf8')

/** A grammar's definition as highlight.js would register it — its aliases, its embedded languages. */
async function definition(name: string) {
  const mod = (await import(/* @vite-ignore */ `highlight.js/lib/languages/${name}`)) as { default: LanguageFn }
  return mod.default(hljs)
}

describe('every language highlighted before A3 is highlighted now', () => {
  it('the map holds the whole former common set, and highlight.js\'s own common list is inside it', () => {
    const own = [...hljsCommon.matchAll(/registerLanguage\('([^']+)'/g)].map((m) => m[1])
    expect(own.length).toBeGreaterThan(30)
    for (const name of own) expect(FORMER_COMMON).toContain(name)
    for (const name of FORMER_COMMON) expect(grammarFor(name)).toBe(name)
    expect([...GRAMMARS].sort()).toEqual([...FORMER_COMMON].sort())
  })

  it.each(FORMER_COMMON)('%s: every alias its grammar declares loads it', async (name) => {
    const def = await definition(name)
    for (const alias of def.aliases ?? []) expect(grammarFor(alias)).toBe(name)
  })

  it.each(FORMER_COMMON)('%s loads and highlights', async (name) => {
    await loadGrammar(name)
    expect(highlightHtml(name, 'x = 1')).not.toBeNull()
  })
})
