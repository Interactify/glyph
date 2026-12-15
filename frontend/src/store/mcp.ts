import { create } from 'zustand'
import { api, mcpServerToConfig as toConfig, type McpServer, type McpServerConfig } from '../lib/api'

type McpState = {
  servers: McpServer[]
  load: () => Promise<void>
  add: (cfg: McpServerConfig) => Promise<void>
  update: (name: string, cfg: McpServerConfig) => Promise<void>
  remove: (name: string) => Promise<void>
  importJson: (obj: unknown) => Promise<string[]>
  reconnect: (name: string) => Promise<void>
  // Pin/unpin a single tool on a server, then PUT the updated config.
  togglePin: (name: string, tool: string) => Promise<void>
}

export const useMcp = create<McpState>((set, get) => ({
  servers: [],
  load: async () => {
    set({ servers: await api.getMcpServers() })
  },
  add: async (cfg) => {
    await api.addMcpServer(cfg)
    await get().load()
  },
  update: async (name, cfg) => {
    await api.updateMcpServer(name, cfg)
    await get().load()
  },
  remove: async (name) => {
    await api.deleteMcpServer(name)
    await get().load()
  },
  importJson: async (obj) => {
    const res = await api.importMcp(obj)
    await get().load()
    return res.imported ?? []
  },
  reconnect: async (name) => {
    await api.reconnectMcpServer(name)
    await get().load()
  },
  togglePin: async (name, tool) => {
    const s = get().servers.find((x) => x.name === name)
    if (!s) return
    const pinned = s.pinned ?? []
    const next = pinned.includes(tool) ? pinned.filter((t) => t !== tool) : [...pinned, tool]
    await api.updateMcpServer(name, { ...toConfig(s), pinned: next })
    await get().load()
  },
}))
