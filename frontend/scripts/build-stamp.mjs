// Stamps every `vite build` with the commit it was built from, as dist/build.json.
//
// The backend serves frontend/dist, and nothing rebuilt it: four features merged on 2026-10-09
// while dist stayed at 2026-10-08, so the person's Glyph served an interface without a video
// player and nothing said why. With the stamp, /api/version can compare what dist was built from
// with the frontend on disk (`ui_stale`) and offer a rebuild — no step for anyone to remember.
import { execFileSync } from 'node:child_process'

/** The git facts a stamp records; `null` commit outside a checkout (the stamp then reads stale). */
export function readGit(cwd) {
  const git = (...args) => execFileSync('git', args, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim()
  try {
    return { commit: git('rev-parse', 'HEAD'), dirty: git('status', '--porcelain', '--', '.') !== '' }
  } catch {
    return { commit: null, dirty: false }
  }
}

export function stampOf(git, now = new Date()) {
  return { commit: git.commit, dirty: git.dirty, built_at: now.toISOString() }
}

/** The Vite plugin: emits build.json next to index.html, in whatever outDir the build writes. */
export function buildStamp(cwd = process.cwd()) {
  return {
    name: 'glyph-build-stamp',
    apply: 'build',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: 'build.json', source: JSON.stringify(stampOf(readGit(cwd)), null, 2) + '\n' })
    },
  }
}
