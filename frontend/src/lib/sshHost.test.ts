import { describe, it, expect } from 'vitest'
import { sshHost } from './sshHost'

const args = (command: string) => JSON.stringify({ command })

describe('sshHost', () => {
  it('extracts a bare host', () => {
    expect(sshHost(args('ssh prod uptime'))).toBe('prod')
  })
  it('extracts user@host', () => {
    expect(sshHost(args('ssh deploy@web1 "cd /app && git pull"'))).toBe('deploy@web1')
  })
  it('skips value-flags before the host', () => {
    expect(sshHost(args('ssh -p 2222 -i ~/.ssh/k prod true'))).toBe('prod')
  })
  it('returns null for non-ssh commands', () => {
    expect(sshHost(args('ls -la /tmp'))).toBeNull()
  })
  it('ignores ssh inside a quoted string', () => {
    expect(sshHost(args('echo "ssh x"'))).toBeNull()
  })
  it('matches ssh after a shell operator', () => {
    expect(sshHost(args('cd /tmp && ssh prod uptime'))).toBe('prod')
  })
  it('skips valueless flags before the host', () => {
    expect(sshHost(args('ssh -q -t prod uptime'))).toBe('prod')
  })
  it('returns null on missing/garbage args', () => {
    expect(sshHost(undefined)).toBeNull()
    expect(sshHost('not json')).toBeNull()
  })
})
