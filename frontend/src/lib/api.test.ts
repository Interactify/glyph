import { describe, it, expect, vi } from 'vitest'
import { api } from './api'

describe('api.enqueueTask', () => {
  it('includes force_skill in POST body when forceSkill is passed', async () => {
    let capturedBody: Record<string, unknown> | null = null
    globalThis.fetch = vi.fn().mockImplementation((_url: string, opts?: RequestInit) => {
      capturedBody = JSON.parse(opts?.body as string)
      return Promise.resolve({ ok: true })
    }) as any

    await api.enqueueTask('session-1', 'task text', '', false, 'grundig', true, 'visual-polish')

    expect(capturedBody).not.toBeNull()
    expect(capturedBody!['force_skill']).toBe('visual-polish')
  })

  it('omits force_skill key when forceSkill is not passed', async () => {
    let capturedBody: Record<string, unknown> | null = null
    globalThis.fetch = vi.fn().mockImplementation((_url: string, opts?: RequestInit) => {
      capturedBody = JSON.parse(opts?.body as string)
      return Promise.resolve({ ok: true })
    }) as any

    await api.enqueueTask('session-1', 'task text', '', false, 'grundig', true)

    expect(capturedBody).not.toBeNull()
    expect(Object.prototype.hasOwnProperty.call(capturedBody, 'force_skill')).toBe(false)
  })
})

describe('api.addGithubRepo', () => {
  it('throws on a non-ok response so a failed clone is not reported as success', async () => {
    globalThis.fetch = vi.fn().mockImplementation(() =>
      Promise.resolve({
        ok: false,
        status: 400,
        json: () => Promise.resolve({ error: 'bad url or private repo (bot not a collaborator?)' }),
      }),
    ) as any

    await expect(api.addGithubRepo('https://github.com/a/b', null, 'gated_pr'))
      .rejects.toThrow('bad url or private repo (bot not a collaborator?)')
  })

  it('does not throw on a 2xx response', async () => {
    globalThis.fetch = vi.fn().mockImplementation(() =>
      Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) }),
    ) as any

    await expect(api.addGithubRepo('https://github.com/a/b', null, 'gated_pr')).resolves.toBeUndefined()
  })
})

describe('api.createSession', () => {
  // Nothing outside PartsPanel read useParts.selectedId, and createSession took no part at all —
  // so clicking a part drew a ring and changed nothing about where a new session would work.
  const capture = () => {
    const seen: { body: Record<string, unknown> | null } = { body: null }
    globalThis.fetch = vi.fn().mockImplementation((_url: string, opts?: RequestInit) => {
      seen.body = JSON.parse(opts?.body as string)
      return Promise.resolve({ ok: true, json: async () => ({ id: 's1' }) })
    }) as any
    return seen
  }

  it('sends the selected part so the session lands in that repository', async () => {
    const seen = capture()
    await api.createSession('p1', 'New session', 'part-abc')
    expect(seen.body!['part_id']).toBe('part-abc')
  })

  it('omits part_id when no part is selected, so the default part still applies', async () => {
    const seen = capture()
    await api.createSession('p1', 'New session', null)
    expect(Object.prototype.hasOwnProperty.call(seen.body, 'part_id')).toBe(false)
  })
})


describe('api.scanParts', () => {
  it('posts to the project parts scan endpoint and returns the discovery contract', async () => {
    const payload = {
      ok: true, root_dir: '/srv', repositories: [], errors: [],
    }
    const fetchMock = vi.fn().mockResolvedValue({ json: async () => payload })
    globalThis.fetch = fetchMock as any

    await expect(api.scanParts('p1')).resolves.toEqual(payload)
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/projects/p1/parts/scan'),
      expect.objectContaining({ method: 'POST' }),
    )
  })
})
