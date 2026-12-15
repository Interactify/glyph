import { describe, it, expect, beforeEach, vi } from 'vitest'
import { useKnowledge } from './knowledge'
import { api } from '../lib/api'

beforeEach(() =>
  useKnowledge.setState({ projectId: null, skills: [], memory: { global: [], project: [] }, tools: [] }),
)

describe('knowledge store', () => {
  it('reads whether the project memory is on, and switches it through the API', async () => {
    globalThis.fetch = vi.fn().mockResolvedValue({
      json: async () => ({ skills: [], memory: { global: [], project: [] }, memory_enabled: false }),
    }) as any
    vi.spyOn(api, 'getArchivedSkills').mockResolvedValue({ skills: [] } as any)
    vi.spyOn(api, 'getTools').mockResolvedValue([] as any)
    await useKnowledge.getState().load('p1')
    expect(useKnowledge.getState().memoryEnabled).toBe(false)

    const put = vi.spyOn(api, 'setProjectMemory').mockResolvedValue({ ok: true, memory_enabled: true })
    await useKnowledge.getState().setMemoryEnabled(true)
    expect(put).toHaveBeenCalledWith('p1', true)
    expect(useKnowledge.getState().memoryEnabled).toBe(true)
    vi.restoreAllMocks()
  })

  it('loads skills and memory for a project', async () => {
    globalThis.fetch = vi.fn().mockResolvedValue({
      json: async () => ({
        skills: [{ name: 'Deploy', description: 'd', body: 'b', tier: 'project' }],
        memory: { global: ['a fact'], project: [] },
      }),
    }) as any

    await useKnowledge.getState().load('p1')
    expect(useKnowledge.getState().projectId).toBe('p1')
    expect(useKnowledge.getState().skills[0].name).toBe('Deploy')
    expect(useKnowledge.getState().memory.global).toContain('a fact')
  })

  it('removeSkill DELETEs with project_id then reloads', async () => {
    useKnowledge.setState({ projectId: 'p1' })
    const calls: any[] = []
    globalThis.fetch = vi.fn().mockImplementation((url: string, opts?: any) => {
      calls.push({ url, opts })
      return Promise.resolve({ json: async () => ({ skills: [], memory: { global: [], project: [] } }) })
    }) as any

    await useKnowledge.getState().removeSkill('Deploy', 'project')
    expect(calls[0].url).toContain('/api/skills')
    expect(calls[0].opts.method).toBe('DELETE')
    expect(JSON.parse(calls[0].opts.body)).toEqual({
      name: 'Deploy',
      tier: 'project',
      project_id: 'p1',
    })
    expect(calls).toHaveLength(4) // delete, then reload (knowledge + archived + tools)
  })
})

describe('knowledge store — tools', () => {
  it('loads tools and toggles one optimistically', async () => {
    vi.spyOn(api, 'getTools').mockResolvedValue([
      { name: 'python', description: '', category: 'local', dangerous: true, enabled: true },
    ])
    const patch = vi.spyOn(api, 'toggleTool').mockResolvedValue()
    await useKnowledge.getState().loadTools('default')
    expect(useKnowledge.getState().tools[0].name).toBe('python')
    await useKnowledge.getState().setToolEnabled('python', false)
    expect(patch).toHaveBeenCalledWith('default', 'python', false)
    expect(useKnowledge.getState().tools[0].enabled).toBe(false)
  })
})

describe('knowledge archive', () => {
  it('loads archived skills and restores one', async () => {
    useKnowledge.setState({ projectId: null, skills: [], archived: [], memory: { global: [], project: [] }, tools: [] })
    const calls: string[] = []
    vi.spyOn(api, 'getArchivedSkills').mockResolvedValue({ skills: [{ name: 'Brew', description: 'd', body: 'b', tier: 'project' }] })
    vi.spyOn(api, 'restoreSkill').mockResolvedValue(undefined)
    vi.spyOn(api, 'getTools').mockResolvedValue([])
    globalThis.fetch = vi.fn().mockImplementation((url: string, opts?: any) => {
      calls.push(`${opts?.method ?? 'GET'} ${url}`)
      return Promise.resolve({ json: async () => ({ skills: [], memory: { global: [], project: [] } }) })
    }) as any

    await useKnowledge.getState().load('p1')
    expect(useKnowledge.getState().archived.map((s) => s.name)).toEqual(['Brew'])

    await useKnowledge.getState().restoreSkill('Brew', 'project')
    expect(api.restoreSkill).toHaveBeenCalledWith('p1', 'Brew', 'project')
  })
})
