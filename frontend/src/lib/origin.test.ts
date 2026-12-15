import { describe, it, expect } from 'vitest'
import { apiBase, wsUrl } from './origin'

describe('origin derivation', () => {
  it('apiBase is the page origin', () => {
    expect(apiBase(undefined, { origin: 'http://192.168.1.20:8765' } as any)).toBe('http://192.168.1.20:8765')
  })
  it('wsUrl uses ws on http and wss on https, same host', () => {
    expect(wsUrl(undefined, { protocol: 'http:', host: '192.168.1.20:8765' } as any)).toBe('ws://192.168.1.20:8765/ws')
    expect(wsUrl(undefined, { protocol: 'https:', host: 'glyph.example' } as any)).toBe('wss://glyph.example/ws')
  })
  it('env override wins', () => {
    expect(apiBase('http://localhost:8765', { origin: 'http://x' } as any)).toBe('http://localhost:8765')
    expect(wsUrl('ws://localhost:8765/ws', { protocol: 'http:', host: 'x' } as any)).toBe('ws://localhost:8765/ws')
  })
})
