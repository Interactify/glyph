import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useParts } from './parts'
import { api } from '../lib/api'
vi.mock('../lib/api')

const part = (id: string, name: string, over = {}) => ({
  id, name, root_dir: `/srv/${name}`, repo_slug: null, kind: '', is_default: 0, ...over,
})

describe('useParts', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    useParts.setState({ parts: [], selectedId: null, loading: false })
  })

  it('loads parts and selects the default one', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [
      part('a', 'backend', { is_default: 1 }), part('b', 'website'),
    ] })
    await useParts.getState().load('p1')
    expect(useParts.getState().parts.map((p) => p.name)).toEqual(['backend', 'website'])
    expect(useParts.getState().selectedId).toBe('a')
  })

  it('keeps an explicit selection across a reload', async () => {
    ;(api.getParts as any).mockResolvedValue({ parts: [
      part('a', 'backend', { is_default: 1 }), part('b', 'website'),
    ] })
    await useParts.getState().load('p1')
    useParts.getState().select('b')
    await useParts.getState().load('p1')
    expect(useParts.getState().selectedId).toBe('b')
  })

  it('surfaces an add failure instead of swallowing it', async () => {
    ;(api.addPart as any).mockResolvedValue({ ok: false, error: 'a part needs a directory' })
    ;(api.getParts as any).mockResolvedValue({ parts: [] })
    const res = await useParts.getState().add('p1', { name: 'x', root_dir: '' })
    expect(res).toEqual({ ok: false, error: 'a part needs a directory' })
  })
})
