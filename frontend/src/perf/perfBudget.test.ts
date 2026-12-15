// The bundle budget of spec §3, as rules. The measurement itself — a production build, gzipped — is
// `npm run perf:budget` (scripts/perf-budget.mjs), too slow for the default run; what is tested here
// is that the script reads Vite's manifest right and holds a table to the budget right, on fixtures.
//
// The real measurement runs here too when asked: `npm run test:perf` (PERF_BUDGET=1) builds the app
// and fails the suite on a broken budget — the pre-merge check, since a heavy static import re-added
// to the entry passes every fixture test (A3 final review M4).
import { describe, expect, it } from 'vitest'
import { BUDGETS, KB, classify, evaluate, format, initialFiles, measure, type Manifest } from '../../scripts/perf-budget.mjs'

const env = (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env ?? {}
// This file's own path, whether the environment serves it as file:// or through Vite's /@fs/ URL.
const HERE = decodeURIComponent(import.meta.url.replace(/^file:\/\//, '').replace(/^https?:\/\/[^/]+\/@fs/, ''))
const FRONTEND = HERE.replace(/\/src\/perf\/perfBudget\.test\.ts$/, '')

describe.runIf(!!env.PERF_BUDGET)('the real build (PERF_BUDGET=1)', () => {
  it('is within the spec §3 budget', () => {
    const table = measure(FRONTEND)
    const result = evaluate(table)
    console.log(format(table, result))
    expect(result.breaches).toEqual([])
    expect(result.ok).toBe(true)
  }, 300_000)
})

// The shape Vite 6 writes to .vite/manifest.json: an entry, a chunk it imports statically (shared
// vendor code), a panel it imports dynamically, and a chunk only that panel imports.
const MANIFEST: Manifest = {
  'index.html': {
    file: 'assets/index-a.js', src: 'index.html', isEntry: true,
    imports: ['_vendor-b.js'], dynamicImports: ['src/components/SettingsPanel.tsx'], css: ['assets/index-a.css'],
  },
  '_vendor-b.js': { file: 'assets/vendor-b.js', name: 'vendor' },
  'src/components/SettingsPanel.tsx': {
    file: 'assets/SettingsPanel-c.js', src: 'src/components/SettingsPanel.tsx', isDynamicEntry: true,
    imports: ['_vendor-b.js', '_forms-d.js'], css: ['assets/SettingsPanel-c.css'],
  },
  '_forms-d.js': { file: 'assets/forms-d.js', name: 'forms' },
}

const files = (gz: Record<string, number>) =>
  Object.entries(gz).map(([file, gzip]) => ({ file, bytes: gzip * 4, gzip }))

describe('what the first screen loads', () => {
  it('is the entry and what it imports statically, never what it imports dynamically', () => {
    expect([...initialFiles(MANIFEST)].sort()).toEqual(['assets/index-a.css', 'assets/index-a.js', 'assets/vendor-b.js'])
  })

  it('follows static imports transitively and survives a cycle', () => {
    const m: Manifest = {
      'index.html': { file: 'assets/e.js', isEntry: true, imports: ['_a.js'] },
      '_a.js': { file: 'assets/a.js', imports: ['_b.js'] },
      '_b.js': { file: 'assets/b.js', imports: ['_a.js'] },
    }
    expect([...initialFiles(m)].sort()).toEqual(['assets/a.js', 'assets/b.js', 'assets/e.js'])
  })

  it('classifies every emitted file, and one the manifest does not name is lazy — never dropped', () => {
    const rows = classify(MANIFEST, files({
      'assets/index-a.js': 100, 'assets/vendor-b.js': 50, 'assets/index-a.css': 10,
      'assets/SettingsPanel-c.js': 30, 'assets/forms-d.js': 20, 'assets/SettingsPanel-c.css': 3,
      'assets/unknown-e.js': 7,
    }))
    const kind = Object.fromEntries(rows.map((r) => [r.file, `${r.kind}/${r.type}`]))
    expect(kind).toEqual({
      'assets/index-a.js': 'initial/js', 'assets/vendor-b.js': 'initial/js', 'assets/index-a.css': 'initial/css',
      'assets/SettingsPanel-c.js': 'lazy/js', 'assets/forms-d.js': 'lazy/js', 'assets/SettingsPanel-c.css': 'lazy/css',
      'assets/unknown-e.js': 'lazy/js',
    })
  })
})

describe('the budget', () => {
  it('is the spec\'s: 250 kB gzip of initial JS, 200 kB gzip per lazy chunk', () => {
    expect(BUDGETS).toEqual({ initialJsGzip: 250 * KB, lazyJsGzip: 200 * KB })
    expect(KB).toBe(1000)
  })

  it('sums the initial JS — two chunks under the limit each can still break it together', () => {
    const r = evaluate([
      { file: 'assets/index.js', type: 'js', kind: 'initial', gzip: 150 * KB },
      { file: 'assets/vendor.js', type: 'js', kind: 'initial', gzip: 101 * KB },
    ])
    expect(r.ok).toBe(false)
    expect(r.initialJsGzip).toBe(251 * KB)
    expect(r.breaches).toEqual([{ rule: 'initial', file: null, gzip: 251 * KB, limit: 250 * KB }])
  })

  it('passes at exactly the limit', () => {
    const r = evaluate([
      { file: 'assets/index.js', type: 'js', kind: 'initial', gzip: 250 * KB },
      { file: 'assets/Settings.js', type: 'js', kind: 'lazy', gzip: 200 * KB },
    ])
    expect(r).toEqual({ ok: true, initialJsGzip: 250 * KB, breaches: [] })
  })

  it('holds each lazy chunk to its own limit and names the one that breaks it', () => {
    const r = evaluate([
      { file: 'assets/index.js', type: 'js', kind: 'initial', gzip: 100 * KB },
      { file: 'assets/Settings.js', type: 'js', kind: 'lazy', gzip: 150 * KB },
      { file: 'assets/highlight.js', type: 'js', kind: 'lazy', gzip: 200 * KB + 1 },
    ])
    expect(r.ok).toBe(false)
    expect(r.breaches).toEqual([{ rule: 'lazy', file: 'assets/highlight.js', gzip: 200 * KB + 1, limit: 200 * KB }])
  })

  it('does not count CSS against the JS budget', () => {
    const r = evaluate([
      { file: 'assets/index.js', type: 'js', kind: 'initial', gzip: 240 * KB },
      { file: 'assets/index.css', type: 'css', kind: 'initial', gzip: 50 * KB },
      { file: 'assets/Settings.css', type: 'css', kind: 'lazy', gzip: 300 * KB },
    ])
    expect(r.ok).toBe(true)
    expect(r.initialJsGzip).toBe(240 * KB)
  })

  // The bundle as measured on 2026-09-24, before A3 (one chunk, no splitting). The script exits 1 on
  // it today; A3 Task 2 is what makes `npm run perf:budget` exit 0.
  it('breaks on the bundle measured before A3', () => {
    const before = [
      { file: 'assets/index-C6Bf4psS.js', type: 'js' as const, kind: 'initial' as const, bytes: 995_640, gzip: 290_480 },
      { file: 'assets/index-CKWkEkqa.css', type: 'css' as const, kind: 'initial' as const, bytes: 62_650, gzip: 11_880 },
    ]
    const r = evaluate(before)
    expect(r.ok).toBe(false)
    expect(r.breaches.map((b) => b.rule)).toEqual(['initial'])
    const text = format(before, r)
    expect(text).toContain('OVER BUDGET: initial JS 290.48 kB > 250.00 kB')
    expect(text).toContain('budget broken')
  })
})
