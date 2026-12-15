// @vitest-environment node
// The build stamp (scripts/build-stamp.mjs): every `vite build` writes dist/build.json naming the
// commit it came from, so the backend can tell an interface older than the code (`ui_stale`). That
// the real vite.config writes it is proven end to end by tests/backend/test_ui_build.py.
import { describe, expect, it } from 'vitest'
import { buildStamp, readGit, stampOf } from '../scripts/build-stamp.mjs'

describe('the build stamp', () => {
  it('emits build.json with the commit the build came from', () => {
    const emitted: { fileName: string; source: string }[] = []
    const plugin = buildStamp() as unknown as { generateBundle: (this: unknown) => void }
    plugin.generateBundle.call({ emitFile: (f: { fileName: string; source: string }) => emitted.push(f) })
    expect(emitted).toHaveLength(1)
    expect(emitted[0].fileName).toBe('build.json')
    const stamp = JSON.parse(emitted[0].source)
    expect(stamp.commit).toMatch(/^[0-9a-f]{40}$/)
    expect(typeof stamp.dirty).toBe('boolean')
  })

  it('records no commit outside a checkout — the backend then reads it as stale', () => {
    expect(readGit('/')).toEqual({ commit: null, dirty: false })
    expect(stampOf({ commit: null, dirty: false }, new Date(0))).toEqual({ commit: null, dirty: false, built_at: '1970-01-01T00:00:00.000Z' })
  })
})
