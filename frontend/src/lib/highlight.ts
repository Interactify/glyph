import { useEffect, useSyncExternalStore } from 'react'
import hljs from 'highlight.js/lib/core'

// Syntax highlighting with the languages loaded on demand (redesign A3, Task 2).
//
// rehype-highlight registered lowlight's whole "common" set — 37 grammars, ~390 kB of the entry
// chunk — before the first screen could paint. Now only highlight.js's core and this module's small
// state are in the entry. The first code block fetches the registry (lib/grammars: which grammars
// exist, and which fence names load which), and each language is its own chunk after that, fetched
// the first time a block asks for it. A language Glyph has no grammar for — or whose chunk fails to
// load — stays plain monospaced text.

type Registry = typeof import('./grammars')
let registry: Registry | null = null
let registryLoad: Promise<Registry | null> | null = null

const loaded = new Set<string>()
const failed = new Set<string>()
/** The grammars each registered grammar embeds (JSX's HTML, a <style>'s CSS, a REPL's Python). */
const embeds = new Map<string, string[]>()
const pending = new Map<string, Promise<void>>()
const listeners = new Set<() => void>()

function subscribe(cb: () => void) {
  listeners.add(cb)
  return () => { listeners.delete(cb) }
}
function notify() {
  for (const cb of [...listeners]) cb()
}

function loadRegistry(): Promise<Registry | null> {
  if (registry) return Promise.resolve(registry)
  registryLoad ??= import('./grammars')
    .then((m) => { registry = m; return m })
    // Plain text for now; the next block to ask tries again.
    .catch(() => { registryLoad = null; return null })
    .finally(notify)
  return registryLoad
}

/** The languages a grammar's modes hand over to (`subLanguage`), among those Glyph can load. Read
 *  off the grammar itself once it is registered, so nothing here is a list to keep up by hand. */
function embeddedIn(name: string, reg: Registry): string[] {
  const out = new Set<string>()
  const seen = new Set<object>()
  const walk = (mode: unknown) => {
    if (!mode || typeof mode !== 'object' || seen.has(mode)) return
    seen.add(mode)
    const m = mode as { subLanguage?: string | string[]; contains?: unknown[]; variants?: unknown[]; starts?: unknown }
    for (const sub of ([] as string[]).concat(m.subLanguage ?? [])) if (sub !== name && sub in reg.LOADERS) out.add(sub)
    m.contains?.forEach(walk)
    m.variants?.forEach(walk)
    walk(m.starts)
  }
  walk(hljs.getLanguage(name))
  return [...out]
}

/** Fetch and register ONE grammar (never waits on another, so two that embed each other cannot wait
 *  on each other). */
function fetchOne(name: string, reg: Registry): Promise<void> {
  if (loaded.has(name)) return Promise.resolve()
  const inFlight = pending.get(name)
  if (inFlight) return inFlight
  const loader = reg.LOADERS[name]
  if (!loader) return Promise.resolve()
  failed.delete(name)
  const p = loader()
    .then((m) => {
      hljs.registerLanguage(name, m.default)
      embeds.set(name, embeddedIn(name, reg))
      loaded.add(name)
    })
    .catch(() => { failed.add(name) /* the block stays plain text; a later block may try again */ })
    .finally(() => {
      pending.delete(name)
      notify()
    })
  pending.set(name, p)
  return p
}

async function loadWith(name: string, reg: Registry, seen: Set<string>): Promise<void> {
  if (seen.has(name) || !(name in reg.LOADERS)) return
  seen.add(name)
  await fetchOne(name, reg)
  await Promise.all((embeds.get(name) ?? []).map((sub) => loadWith(sub, reg, seen)))
}

/** Fetch and register the grammar a fence name (`ts`, `html`, `python`…) loads, and every grammar it
 *  embeds; resolves when all of them are usable — or have failed, and that part stays plain. */
export async function loadGrammar(lang: string): Promise<void> {
  const reg = await loadRegistry()
  const name = reg?.grammarFor(lang)
  if (reg && name) await loadWith(name, reg, new Set())
}

/** Whether a registered grammar can highlight now: it is registered, and so is every grammar it
 *  embeds (or that one failed, and its part stays plain). Highlighting before an embedded grammar
 *  arrived would leave that part plain until something else happened to re-render the block. */
function readyGrammar(name: string, seen: Set<string>): boolean {
  if (seen.has(name)) return true
  seen.add(name)
  if (!loaded.has(name)) return false
  return (embeds.get(name) ?? []).every((sub) => failed.has(sub) || readyGrammar(sub, seen))
}

/** Whether a block fenced as `lang` can be highlighted now. */
export function isReady(lang: string | null | undefined): boolean {
  const name = registry?.grammarFor(lang)
  return !!name && readyGrammar(name, new Set())
}

/**
 * Whether a block fenced as `lang` can be highlighted, starting the load if not. The snapshot is this
 * one block's boolean, so a block re-renders only when ITS language (and what that embeds) arrives —
 * not when any other language does, and nothing outside the block re-renders at all.
 */
export function useGrammar(lang: string | null): boolean {
  const ready = useSyncExternalStore(subscribe, () => isReady(lang))
  useEffect(() => {
    if (lang && !ready) void loadGrammar(lang)
  }, [lang, ready])
  return ready
}

/**
 * highlight.js's HTML for `code` fenced as `lang`, once its grammar is registered. highlight.js
 * escapes every piece of the source text itself and emits only `<span class="hljs-…">` around it, so
 * the result is safe to set as markup even though the code came from a model.
 */
export function highlightHtml(lang: string, code: string): string | null {
  const name = registry?.grammarFor(lang)
  if (!name || !loaded.has(name)) return null
  try {
    return hljs.highlight(code, { language: name, ignoreIllegals: true }).value
  } catch {
    return null
  }
}
