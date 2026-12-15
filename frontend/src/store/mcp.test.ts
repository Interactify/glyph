import { describe, it, expect, beforeEach, vi } from 'vitest'
import type { McpServer } from '../lib/api'

const SERVER: McpServer = {
  name: 'fs',
  transport: 'stdio',
  command: 'npx',
  args: ['-y', 'server-fs'],
  env: {},
  url: null,
  auth: null,
  trusted: true,
  pinned: ['read'],
  enabled: true,
  state: 'connected',
  tools: 3,
  error: null,
}

// I3: a provisioned-style server carrying the four fields the old toConfig dropped — a fresh
// PUT built from it (any toggle, e.g. togglePin below) must still carry all four.
const GODOT_SERVER: McpServer = {
  ...SERVER,
  name: 'fennara:p1:game',
  project_id: 'p1',
  cwd: '/repo/game',
  connect_timeout: 20,
  call_timeout: 300,
}

vi.mock('../lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/api')>()
  return {
    ...actual, // keep the real mcpServerToConfig — it's the single shared toConfig (I3)
    api: {
      getMcpServers: vi.fn(async () => [SERVER]),
      addMcpServer: vi.fn(async () => ({ ok: true })),
      updateMcpServer: vi.fn(async () => ({ ok: true })),
      deleteMcpServer: vi.fn(async () => ({ ok: true })),
      importMcp: vi.fn(async () => ({ ok: true, imported: ['a', 'b'] })),
      reconnectMcpServer: vi.fn(async () => ({ ok: true })),
      getMcpServerTools: vi.fn(async () => []),
    },
  }
})

import { useMcp } from './mcp'
import { api } from '../lib/api'

beforeEach(() => {
  vi.clearAllMocks()
  useMcp.setState({ servers: [] })
})

describe('mcp store', () => {
  it('load fills servers from the api', async () => {
    await useMcp.getState().load()
    expect(api.getMcpServers).toHaveBeenCalled()
    expect(useMcp.getState().servers[0].name).toBe('fs')
  })

  it('add posts the config then reloads', async () => {
    const cfg = { name: 'x', transport: 'http' as const, url: 'http://h', trusted: false, enabled: true }
    await useMcp.getState().add(cfg)
    expect(api.addMcpServer).toHaveBeenCalledWith(cfg)
    expect(api.getMcpServers).toHaveBeenCalled() // reload
  })

  it('update PUTs and reloads', async () => {
    const cfg = { name: 'fs', transport: 'stdio' as const, trusted: true, enabled: false }
    await useMcp.getState().update('fs', cfg)
    expect(api.updateMcpServer).toHaveBeenCalledWith('fs', cfg)
    expect(api.getMcpServers).toHaveBeenCalled()
  })

  it('remove deletes then reloads', async () => {
    await useMcp.getState().remove('fs')
    expect(api.deleteMcpServer).toHaveBeenCalledWith('fs')
    expect(api.getMcpServers).toHaveBeenCalled()
  })

  it('importJson posts the object and returns imported names', async () => {
    const obj = { mcpServers: { a: {}, b: {} } }
    const imported = await useMcp.getState().importJson(obj)
    expect(api.importMcp).toHaveBeenCalledWith(obj)
    expect(imported).toEqual(['a', 'b'])
    expect(api.getMcpServers).toHaveBeenCalled()
  })

  it('reconnect calls the api then reloads', async () => {
    await useMcp.getState().reconnect('fs')
    expect(api.reconnectMcpServer).toHaveBeenCalledWith('fs')
    expect(api.getMcpServers).toHaveBeenCalled()
  })

  it('togglePin adds an unpinned tool and PUTs the new pinned list', async () => {
    useMcp.setState({ servers: [SERVER] })
    await useMcp.getState().togglePin('fs', 'write')
    expect(api.updateMcpServer).toHaveBeenCalledWith(
      'fs',
      expect.objectContaining({ name: 'fs', pinned: ['read', 'write'] }),
    )
  })

  it('togglePin removes an already-pinned tool', async () => {
    useMcp.setState({ servers: [SERVER] })
    await useMcp.getState().togglePin('fs', 'read')
    expect(api.updateMcpServer).toHaveBeenCalledWith(
      'fs',
      expect.objectContaining({ pinned: [] }),
    )
  })

  // I3: project_id/cwd/connect_timeout/call_timeout used to be dropped by every write built from
  // a server row (both toConfig copies omitted them) — a trust or pin toggle silently wiped a
  // provisioned server's cwd and both timeouts. togglePin exercises the shared toConfig same as
  // the trust pill does.
  it('togglePin carries cwd and both timeouts through the PUT, not just name/pinned', async () => {
    useMcp.setState({ servers: [GODOT_SERVER] })
    await useMcp.getState().togglePin('fennara:p1:game', 'write')
    expect(api.updateMcpServer).toHaveBeenCalledWith(
      'fennara:p1:game',
      expect.objectContaining({
        project_id: 'p1', cwd: '/repo/game', connect_timeout: 20, call_timeout: 300,
      }),
    )
  })
})
