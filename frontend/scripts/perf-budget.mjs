#!/usr/bin/env node
// The bundle-size budget of redesign spec §3, measured instead of estimated.
//
//   npm run perf:budget
//
// Builds the app into a fresh temp directory OUTSIDE the repo (never into dist/, never into the main
// checkout), gzips every emitted JS and CSS file at level 9, prints one table, and exits non-zero
// when a budget is broken:
//   - initial JS: the entry chunk plus every chunk it imports statically (what the first screen
//     downloads before anything runs), summed, at most 250 kB gzip;
//   - every lazy JS chunk (reached only through a dynamic import()) at most 200 kB gzip on its own.
// CSS is reported but not budgeted — the spec's budget is on JS.
//
// "Initial" and "lazy" are read from Vite's own manifest (.vite/manifest.json), switched on for this
// build only with --manifest, so the default build output is unchanged. kB = 1000 bytes, the unit
// Vite's own build report prints, so the two tables can be compared line by line.
//
// It is NOT part of the default `vitest run` (a production build is too slow for the unit suite). The
// pure parts — `classify` and `evaluate` — are exported and tested there on fixtures
// (src/perf/perfBudget.test.ts), and `npm run test:perf` runs `measure` in that suite as a test: the
// pre-merge check that fails when a heavy static import comes back into the entry.

import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { gzipSync } from 'node:zlib'

export const KB = 1000

/** The spec §3 budgets, in gzip bytes. */
export const BUDGETS = {
  /** Sum over the initial JS (entry + its static imports). */
  initialJsGzip: 250 * KB,
  /** Each lazy JS chunk on its own. */
  lazyJsGzip: 200 * KB,
}

/**
 * Which emitted files the first screen loads, from Vite's manifest.
 *
 * @param {Record<string, {file: string, isEntry?: boolean, imports?: string[], css?: string[]}>} manifest
 * @returns {Set<string>} output paths (relative to outDir, e.g. "assets/index-abc.js") loaded initially
 */
export function initialFiles(manifest) {
  const initial = new Set()
  const seen = new Set()
  const visit = (key) => {
    if (seen.has(key)) return
    seen.add(key)
    const chunk = manifest[key]
    if (!chunk) return
    initial.add(chunk.file)
    for (const css of chunk.css ?? []) initial.add(css)
    // Static imports only: a dynamic import() is exactly what makes a chunk lazy.
    for (const dep of chunk.imports ?? []) visit(dep)
  }
  for (const [key, chunk] of Object.entries(manifest)) if (chunk.isEntry) visit(key)
  return initial
}

/**
 * One row per emitted JS/CSS file.
 *
 * @param {Record<string, any>} manifest Vite's .vite/manifest.json
 * @param {{file: string, bytes: number, gzip: number}[]} files every emitted .js/.css, sizes measured
 * @returns {{file: string, type: 'js'|'css', kind: 'initial'|'lazy', bytes: number, gzip: number}[]}
 *   Anything the manifest does not place on the first screen is `lazy` — a file it does not name at
 *   all is budgeted as lazy too, rather than silently left out.
 */
export function classify(manifest, files) {
  const initial = initialFiles(manifest)
  return files.map((f) => ({
    file: f.file,
    type: f.file.endsWith('.css') ? 'css' : 'js',
    kind: initial.has(f.file) ? 'initial' : 'lazy',
    bytes: f.bytes,
    gzip: f.gzip,
  }))
}

/**
 * Hold a table to the budgets. Pure: no build, no files.
 *
 * @param {{file: string, type: 'js'|'css', kind: 'initial'|'lazy', gzip: number}[]} table
 * @param {typeof BUDGETS} [budgets]
 * @returns {{ok: boolean, initialJsGzip: number, breaches: {rule: 'initial'|'lazy', file: string|null, gzip: number, limit: number}[]}}
 */
export function evaluate(table, budgets = BUDGETS) {
  const js = table.filter((r) => r.type === 'js')
  const initialJsGzip = js.filter((r) => r.kind === 'initial').reduce((n, r) => n + r.gzip, 0)
  const breaches = []
  if (initialJsGzip > budgets.initialJsGzip) {
    breaches.push({ rule: 'initial', file: null, gzip: initialJsGzip, limit: budgets.initialJsGzip })
  }
  for (const r of js) {
    if (r.kind === 'lazy' && r.gzip > budgets.lazyJsGzip) {
      breaches.push({ rule: 'lazy', file: r.file, gzip: r.gzip, limit: budgets.lazyJsGzip })
    }
  }
  return { ok: breaches.length === 0, initialJsGzip, breaches }
}

const kb = (n) => `${(n / KB).toFixed(2)} kB`

/** The table as text, largest first within initial, then lazy. */
export function format(table, result, budgets = BUDGETS) {
  const rows = [...table].sort((a, b) =>
    (a.kind === b.kind ? 0 : a.kind === 'initial' ? -1 : 1) || b.gzip - a.gzip)
  const w = Math.max(4, ...rows.map((r) => r.file.length))
  const line = (c1, c2, c3, c4) => `${c1.padEnd(w)}  ${c2.padEnd(7)}  ${c3.padStart(11)}  ${c4.padStart(11)}`
  const out = [line('file', 'kind', 'raw', 'gzip -9'), '-'.repeat(w + 36)]
  for (const r of rows) out.push(line(r.file, r.kind, kb(r.bytes), kb(r.gzip)))
  const css = table.filter((r) => r.type === 'css' && r.kind === 'initial').reduce((n, r) => n + r.gzip, 0)
  out.push('')
  out.push(`initial JS: ${kb(result.initialJsGzip)} gzip (budget ${kb(budgets.initialJsGzip)})`)
  out.push(`initial CSS: ${kb(css)} gzip (reported, not budgeted)`)
  const lazy = table.filter((r) => r.type === 'js' && r.kind === 'lazy')
  out.push(`lazy JS chunks: ${lazy.length} (each budget ${kb(budgets.lazyJsGzip)})`)
  for (const b of result.breaches) {
    out.push(b.rule === 'initial'
      ? `OVER BUDGET: initial JS ${kb(b.gzip)} > ${kb(b.limit)}`
      : `OVER BUDGET: lazy chunk ${b.file} ${kb(b.gzip)} > ${kb(b.limit)}`)
  }
  out.push(result.ok ? 'within budget' : 'budget broken')
  return out.join('\n')
}

function walk(dir) {
  const out = []
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) out.push(...walk(p))
    else out.push(p)
  }
  return out
}

/** Build into a temp dir, measure, remove it. Returns the classified table. */
export function measure(frontendDir) {
  const outDir = mkdtempSync(join(tmpdir(), 'glyph-perf-budget-'))
  try {
    const vite = join(frontendDir, 'node_modules', 'vite', 'bin', 'vite.js')
    // --configLoader runner: load vite.config.ts in memory instead of writing a bundled copy into
    // node_modules/.vite-temp. --manifest: this build only; the default build emits none.
    const r = spawnSync(process.execPath, [vite, 'build', '--outDir', outDir, '--emptyOutDir',
      '--manifest', '--configLoader', 'runner', '--logLevel', 'error'],
      // A production build whoever runs this: under vitest (npm run test:perf) NODE_ENV is "test",
      // and a build that inherits it bundles React's development build — 269 kB instead of 190.
      { cwd: frontendDir, stdio: 'inherit', env: { ...process.env, NODE_ENV: 'production' } })
    if (r.status !== 0) throw new Error(`vite build failed (exit ${r.status})`)
    const manifestPath = join(outDir, '.vite', 'manifest.json')
    if (!existsSync(manifestPath)) throw new Error('vite build wrote no .vite/manifest.json')
    const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
    const files = walk(outDir)
      .filter((p) => /\.(js|mjs|css)$/.test(p) && !p.includes(`${sep}.vite${sep}`))
      .map((p) => {
        const buf = readFileSync(p)
        return { file: relative(outDir, p).split(sep).join('/'), bytes: buf.length,
                 gzip: gzipSync(buf, { level: 9 }).length }
      })
    return classify(manifest, files)
  } finally {
    rmSync(outDir, { recursive: true, force: true })
  }
}

function main() {
  const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), '..')
  const table = measure(frontendDir)
  const result = evaluate(table)
  console.log(format(table, result))
  process.exit(result.ok ? 0 : 1)
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    main()
  } catch (e) {
    console.error(String(e?.message ?? e))
    process.exit(2)
  }
}
