import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('../lib/api', () => ({ api: {
  getGithubRepos: vi.fn(async () => [{ slug: 'a__b', autonomy_level: 'propose' }]),
  addGithubRepo: vi.fn(async () => {}), removeGithubRepo: vi.fn(async () => {}),
  setGithubRepoAutonomy: vi.fn(async () => {}), syncGithubRepo: vi.fn(async () => {}),
  githubStatus: vi.fn(async () => ({ configured: true, bot_login: 'glyph-bot', gh_available: true })),
  setGithubToken: vi.fn(async () => ({ ok: true, bot_login: 'glyph-bot' })),
} }))

import { useRepos } from './repos'
import { api } from '../lib/api'

beforeEach(() => { useRepos.setState({ repos: [], status: null }); vi.clearAllMocks() })

describe('repos store', () => {
  it('load fills repos', async () => {
    await useRepos.getState().load()
    expect(useRepos.getState().repos).toHaveLength(1)
  })
  it('setAutonomy calls api then reloads', async () => {
    await useRepos.getState().setAutonomy('a__b', 'auto')
    expect(api.setGithubRepoAutonomy).toHaveBeenCalledWith('a__b', 'auto')
    expect(api.getGithubRepos).toHaveBeenCalled()
  })
})
