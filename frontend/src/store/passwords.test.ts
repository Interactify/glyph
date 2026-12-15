import { describe, it, expect, vi, beforeEach } from 'vitest'
import { api } from '../lib/api'
import { usePasswords } from './passwords'

beforeEach(() => usePasswords.setState({ pending: [] }))

describe('passwords store', () => {
  it('adds a request, resolves via the endpoint, and never retains the password', async () => {
    const spy = vi.spyOn(api, 'resolvePassword').mockResolvedValue(undefined as never)
    usePasswords.getState().add({ id: 'p1', prompt: 'sudo' })
    expect(usePasswords.getState().pending).toHaveLength(1)
    await usePasswords.getState().submit('p1', 's3cret')
    expect(spy).toHaveBeenCalledWith('p1', 's3cret')
    expect(usePasswords.getState().pending).toHaveLength(0)
    expect(JSON.stringify(usePasswords.getState())).not.toContain('s3cret')
  })
})

describe('a withdrawn prompt', () => {
  it('leaves the screen', () => {
    usePasswords.getState().add({ id: 'p1', prompt: 'ssh password for host' })
    usePasswords.getState().add({ id: 'p2', prompt: 'sudo password for host' })
    // p1's command was killed; nobody is listening for its answer any more.
    usePasswords.getState().remove('p1')
    expect(usePasswords.getState().pending.map((p) => p.id)).toEqual(['p2'])
  })

  it('withdrawing one that is not there changes nothing', () => {
    usePasswords.getState().add({ id: 'p1', prompt: 'ssh password for host' })
    usePasswords.getState().remove('nope')
    expect(usePasswords.getState().pending).toHaveLength(1)
  })
})
