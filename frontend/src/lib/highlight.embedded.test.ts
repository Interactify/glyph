// lowlight registered every grammar up front, so the HTML inside JSX, the CSS inside a <style>, the
// Python inside a REPL transcript and the commands in a console session were coloured. With grammars
// loaded on demand, a grammar arrives together with the ones it embeds — or those parts go plain.
//
// Each case starts from an empty registry: highlight.js's core is one shared instance (it is CJS, and
// stays cached across module resets), so its languages are unregistered, and lib/highlight is imported
// fresh so its own record of what is loaded is empty too.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import hljs from 'highlight.js/lib/core'

beforeEach(() => {
  for (const name of hljs.listLanguages()) hljs.unregisterLanguage(name)
  vi.resetModules()
})

describe('a grammar arrives with the languages it embeds', () => {
  it.each([
    ['javascript', 'const el = <div className="x">hi</div>', 'hljs-tag'],
    ['typescript', 'const el = <div className="x">hi</div>', 'hljs-tag'],
    ['xml', '<style>body { color: red }</style>', 'hljs-selector-tag'],
    ['markdown', '<b>bold</b> text', 'hljs-tag'],
    ['python-repl', '>>> def f():\n...     return 1', 'hljs-keyword'],
    ['shell', '$ echo "hi" | grep h', 'hljs-built_in'],
    ['php-template', '<p><?php echo $x; ?></p>', 'hljs-variable'],
  ])('%s colours what it embeds', async (name, code, cls) => {
    const { loadGrammar, highlightHtml } = await import('./highlight')
    expect(hljs.listLanguages()).toEqual([])
    await loadGrammar(name)
    expect(highlightHtml(name, code)).toContain(cls)
  })

  it('a block is ready only once what it embeds has arrived', async () => {
    const { loadGrammar, isReady } = await import('./highlight')
    const p = loadGrammar('jsx')
    expect(isReady('jsx')).toBe(false)
    await p
    expect(isReady('jsx')).toBe(true)
    expect(hljs.getLanguage('xml')).toBeTruthy()
    expect(hljs.getLanguage('css')).toBeTruthy()
  })
})
