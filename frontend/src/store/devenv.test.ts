import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('../lib/api', () => ({
  api: {
    devenvStatus: vi.fn(),
    devenvStart: vi.fn(),
    devenvStop: vi.fn(),
  },
}))

import { useDevEnv } from './devenv'
import { api } from '../lib/api'

beforeEach(() => {
  vi.resetAllMocks()
  useDevEnv.setState({ services: [], running: false, error: null, busy: false, preview: null })
})

describe('devenv store', () => {
  // The API boundary carries each service's port/url/lan_url intact, but `merge` rebuilt the
  // service object field-by-field and silently dropped them. Prove they survive.
  it('carries a service\'s port, url and lan_url through merge on start', async () => {
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true,
      services: [{ name: 'dev', where: 'host', start: 'npm run dev', source: 'detected',
                   state: 'ready', reason: "saw 'ready in'",
                   port: 5273, url: 'http://localhost:5273/', lan_url: 'http://192.168.1.5:5273/' }],
    })
    await useDevEnv.getState().start('p1')
    expect(useDevEnv.getState().services[0]).toMatchObject({
      port: 5273, url: 'http://localhost:5273/', lan_url: 'http://192.168.1.5:5273/',
    })
  })

  it('carries a service\'s port, url and lan_url through merge on load', async () => {
    ;(api.devenvStatus as any).mockResolvedValue({
      ok: true, running: true,
      services: [{ name: 'dev', where: 'host', start: 'npm run dev',
                   state: 'running', port: 5273, url: 'http://localhost:5273/',
                   lan_url: 'http://192.168.1.5:5273/' }],
    })
    await useDevEnv.getState().load('p1')
    expect(useDevEnv.getState().services[0]).toMatchObject({
      port: 5273, url: 'http://localhost:5273/', lan_url: 'http://192.168.1.5:5273/',
    })
  })

  // `preview` (specifically `lan_url`) has to live in the store, not a component's local state,
  // or it evaporates the moment `DevEnvPanel` unmounts (e.g. a tab switch).
  it('keeps preview in the store across a load for the same project', async () => {
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true, services: [],
      preview: { written: true, url: 'http://localhost:5273/', reason: 'observed at http://localhost:5273/',
                 lan_url: 'http://192.168.1.5:5273/' },
    })
    await useDevEnv.getState().start('p1')
    expect(useDevEnv.getState().preview?.lan_url).toBe('http://192.168.1.5:5273/')

    ;(api.devenvStatus as any).mockResolvedValue({ ok: true, running: true, services: [] })
    await useDevEnv.getState().load('p1') // e.g. remounting DevEnvPanel for the same project
    expect(useDevEnv.getState().preview?.lan_url).toBe('http://192.168.1.5:5273/')
  })

  it('clears preview when a different project is loaded, so it never shows under the wrong project', async () => {
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true, services: [],
      preview: { written: true, url: 'http://localhost:5273/', reason: 'observed at http://localhost:5273/',
                 lan_url: 'http://192.168.1.5:5273/' },
    })
    await useDevEnv.getState().start('p1')
    expect(useDevEnv.getState().preview).not.toBeNull()

    ;(api.devenvStatus as any).mockResolvedValue({ ok: true, running: false, services: [] })
    await useDevEnv.getState().load('p2')
    expect(useDevEnv.getState().preview).toBeNull()
  })
})
