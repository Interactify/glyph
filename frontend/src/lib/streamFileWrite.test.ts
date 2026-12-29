import { describe, it, expect } from 'vitest'
import {
  describeStreamingWrite,
  extractPartialJsonStrings,
  langFromPath,
  parseCompletedFileWrite,
  parseStreamingFileCall,
} from './streamFileWrite'

describe('extractPartialJsonStrings', () => {
  it('extracts completed and still-streaming top-level string fields', () => {
    const raw = '{"action": "write", "path": "src/App.tsx", "content": "import React\\nconst x = 1'
    const res = extractPartialJsonStrings(raw)
    expect(res.values).toEqual({
      action: 'write',
      path: 'src/App.tsx',
      content: 'import React\nconst x = 1',
    })
    expect(res.activeKey).toBe('content')
  })

  it('drops an incomplete escape sequence at EOF cleanly without emitting a trailing backslash', () => {
    expect(extractPartialJsonStrings('{"content": "line 1\\').values.content).toBe('line 1')
    expect(extractPartialJsonStrings('{"content": "line 1\\u00').values.content).toBe('line 1')
    expect(extractPartialJsonStrings('{"content": "line 1\\u0041').values.content).toBe('line 1A')
  })

  it('skips non-string values like numbers, booleans, and nested objects', () => {
    const raw = '{"start_line": 10, "meta": {"a": [1, "b"]}, "action": "write", "path": "a.py", "content": "ok"}'
    const res = extractPartialJsonStrings(raw)
    expect(res.values.path).toBe('a.py')
    expect(res.values.content).toBe('ok')
    expect(res.activeKey).toBeNull()
  })
})

describe('parseStreamingFileCall', () => {
  it('parses a partial files write call incrementally', () => {
    const p1 = parseStreamingFileCall('files', '{"action": "write", "path": "src/foo.ts"')
    expect(p1).toMatchObject({
      kind: 'write',
      path: 'src/foo.ts',
      folder: 'src',
      name: 'foo.ts',
      content: '',
      lines: 0,
    })

    const p2 = parseStreamingFileCall(
      'files',
      '{"action": "write", "path": "src/foo.ts", "content": "const a = 1\\nconst b = 2',
    )
    expect(p2).toMatchObject({
      kind: 'write',
      path: 'src/foo.ts',
      content: 'const a = 1\nconst b = 2',
      lines: 2,
      addedLines: 2,
      activeField: 'content',
    })
    expect(describeStreamingWrite(p2!)).toBe('writing src/foo.ts · 2 lines')
  })

  it('parses a partial files edit call with find and replace line counts', () => {
    const p = parseStreamingFileCall(
      'files',
      '{"action": "edit", "path": "src/a.py", "find": "old1\\nold2", "replace": "new1\\nnew2\\nnew3',
    )
    expect(p).toMatchObject({
      kind: 'edit',
      path: 'src/a.py',
      find: 'old1\nold2',
      replace: 'new1\nnew2\nnew3',
      removedLines: 2,
      addedLines: 3,
      activeField: 'replace',
    })
    expect(describeStreamingWrite(p!)).toBe('editing src/a.py · +3 -2')
  })

  it('ignores files read and list actions and non-write tools', () => {
    expect(parseStreamingFileCall('files', '{"action": "read", "path": "a.ts"}')).toBeNull()
    expect(parseStreamingFileCall('files', '{"action": "list", "path": "."}')).toBeNull()
    expect(parseStreamingFileCall('shell', '{"command": "echo hi"}')).toBeNull()
    // Does not flash before action is known when only path has arrived
    expect(parseStreamingFileCall('files', '{"path": "a.ts"')).toBeNull()
    // Infers write once write-only `content` field appears before action
    expect(parseStreamingFileCall('files', '{"path": "a.ts", "content": "hi')?.kind).toBe('write')
  })

  it('supports MCP write_file and edit_file tools', () => {
    const mcpWrite = parseStreamingFileCall('fennara_abc__write_file', '{"file_path":"scripts/player.gd","content":"extends Node')
    expect(mcpWrite).toMatchObject({ kind: 'write', path: 'scripts/player.gd', name: 'player.gd' })

    const mcpEdit = parseStreamingFileCall('edit_file', '{"path":"a.ts","old_string":"x","new_string":"y"}')
    expect(mcpEdit).toMatchObject({ kind: 'edit', find: 'x', replace: 'y' })
  })
})

describe('parseCompletedFileWrite & langFromPath', () => {
  it('parses completed write/edit args and infers language + badge', () => {
    const w = parseCompletedFileWrite('files', JSON.stringify({ action: 'write', path: 'src/App.tsx', content: 'export default 1' }))
    expect(w).toMatchObject({ kind: 'write', name: 'App.tsx', lines: 1 })
    expect(parseCompletedFileWrite('files', JSON.stringify({ action: 'read', path: 'src/App.tsx' }))).toBeNull()

    expect(langFromPath('src/App.tsx')).toEqual({ lang: 'typescript', badge: 'TSX' })
    expect(langFromPath('backend/app.py')).toEqual({ lang: 'python', badge: 'PY' })
    expect(langFromPath('Makefile')).toEqual({ lang: 'makefile', badge: 'MAKE' })
    expect(langFromPath('scripts/hero.gd')).toEqual({ lang: null, badge: 'GD' })
  })
})
